"""Compression backend for the ShanmugaCLI compress command."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
PDF_EXTENSIONS = {".pdf"}
VIDEO_EXTENSIONS = {
    ".avi",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".webm",
    ".wmv",
}


def result(ok: bool, **values: object) -> None:
    print(json.dumps({"ok": ok, **values}))


def output_path(source: Path, suffix: str) -> Path:
    candidate = source.with_name(f"{source.stem}_{suffix}{source.suffix}")
    number = 2
    while candidate.exists():
        candidate = source.with_name(f"{source.stem}_{suffix}_{number}{source.suffix}")
        number += 1
    return candidate


def video_output_path(source: Path) -> Path:
    candidate = source.with_name(f"{source.stem}_compressed.mp4")
    number = 2
    while candidate.exists():
        candidate = source.with_name(f"{source.stem}_compressed_{number}.mp4")
        number += 1
    return candidate


def zip_path(source: Path) -> Path:
    candidate = source.with_suffix(".zip")
    number = 2
    while candidate.exists():
        candidate = source.with_name(f"{source.stem}_{number}.zip")
        number += 1
    return candidate


def compress_image(source: Path, level: str) -> Path:
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "Image compression requires Pillow. Install it with: python -m pip install Pillow"
        ) from exc

    destination = output_path(source, f"compressed_{level}")
    with Image.open(source) as image:
        if source.suffix.lower() in {".jpg", ".jpeg"}:
            quality = {"high": 90, "balanced": 75, "small": 50}[level]
            if image.mode not in {"RGB", "L"}:
                image = image.convert("RGB")
            image.save(
                destination,
                quality=quality,
                optimize=True,
                progressive=True,
            )
        else:
            colors = {"high": 256, "balanced": 128, "small": 64}[level]
            if image.mode not in {"P", "L"}:
                image = image.convert("RGBA")
            image = image.quantize(colors=colors)
            image.save(destination, optimize=True, compress_level=9)
    return destination


def compress_pdf(source: Path, level: str) -> Path:
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError(
            "PDF compression requires PyMuPDF. Install it with: python -m pip install PyMuPDF"
        ) from exc

    destination = output_path(source, f"compressed_{level}")
    document = fitz.open(source)
    try:
        document.save(
            destination,
            garbage=4,
            clean=True,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
        )
    finally:
        document.close()
    return destination


def ffmpeg_executable(name: str) -> str:
    executable = shutil.which(name)
    if executable is None:
        raise RuntimeError(
            "Video compression requires FFmpeg. Install FFmpeg and add it to PATH."
        )
    return executable


def video_duration(source: Path) -> float:
    try:
        probe = subprocess.run(
            [ffmpeg_executable("ffprobe"), "-v", "error", "-show_entries",
             "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(source)],
            capture_output=True,
            text=True,
            check=True,
        )
        duration = float(probe.stdout.strip())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("Could not read the video's duration with FFprobe.") from exc
    if duration <= 0:
        raise RuntimeError("The video duration must be greater than zero.")
    return duration


def compress_video(
    source: Path, compression_percent: int, quality_reduction_percent: int
) -> tuple[Path, int]:
    duration = video_duration(source)
    destination = video_output_path(source)
    original_size = source.stat().st_size
    estimated_size = max(
        1,
        round(original_size * (100 - compression_percent) / 100),
    )
    target_total_bitrate = estimated_size * 8 / duration
    audio_bitrate = max(64_000, min(160_000, round(target_total_bitrate * 0.12)))
    video_bitrate = max(100_000, round(target_total_bitrate - audio_bitrate))
    crf = round(18 + quality_reduction_percent * 0.22)

    command = [
        ffmpeg_executable("ffmpeg"),
        "-y",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-b:v",
        str(video_bitrate),
        "-maxrate",
        str(video_bitrate),
        "-bufsize",
        str(video_bitrate * 2),
        "-crf",
        str(crf),
        "-c:a",
        "aac",
        "-b:a",
        str(audio_bitrate),
        "-movflags",
        "+faststart",
        str(destination),
    ]
    try:
        subprocess.run(command, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) else ""
        raise RuntimeError(
            f"FFmpeg could not compress the video.{f' {detail}' if detail else ''}"
        ) from exc
    return destination, estimated_size


def compress_to_zip(source: Path) -> Path:
    destination = zip_path(source)
    with zipfile.ZipFile(
        destination,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        archive.write(source, arcname=source.name)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description="Compress a supported file.")
    parser.add_argument("action", choices=("compress", "zip"))
    parser.add_argument("--path", required=True)
    parser.add_argument("--level", choices=("high", "balanced", "small"))
    parser.add_argument("--compression-percent", type=int)
    parser.add_argument("--quality-reduction-percent", type=int)
    args = parser.parse_args()

    source = Path(args.path).expanduser().resolve()
    if not source.is_file():
        result(False, error="The selected path is not a file.")
        return 1

    extension = source.suffix.lower()
    supported_extensions = IMAGE_EXTENSIONS | PDF_EXTENSIONS | VIDEO_EXTENSIONS
    if extension not in supported_extensions:
        result(False, error="Only JPG, PNG, PDF, and common video files are supported.")
        return 1

    if args.action == "compress" and not args.level:
        if extension not in VIDEO_EXTENSIONS:
            result(False, error="A compression level is required.")
            return 1
    if extension in VIDEO_EXTENSIONS and args.action == "compress":
        if args.compression_percent is None or args.quality_reduction_percent is None:
            result(False, error="Video compression and quality percentages are required.")
            return 1
        if not 1 <= args.compression_percent <= 95:
            result(False, error="Compression percentage must be between 1 and 95.")
            return 1
        if not 0 <= args.quality_reduction_percent <= 80:
            result(False, error="Quality reduction must be between 0 and 80.")
            return 1

    try:
        estimated_size = None
        if args.action == "zip":
            destination = compress_to_zip(source)
        elif extension in VIDEO_EXTENSIONS:
            destination, estimated_size = compress_video(
                source,
                args.compression_percent,
                args.quality_reduction_percent,
            )
        elif extension in IMAGE_EXTENSIONS:
            destination = compress_image(source, args.level)
        else:
            destination = compress_pdf(source, args.level)
        result(
            True,
            source=str(source),
            destination=str(destination),
            original_size=source.stat().st_size,
            compressed_size=destination.stat().st_size,
            estimated_size=estimated_size,
            actual_reduction_percent=round(
                (1 - destination.stat().st_size / source.stat().st_size) * 100,
                1,
            ),
        )
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        result(False, error=str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
