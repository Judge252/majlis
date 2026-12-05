"""Temporary local chunking for provider upload limits (ticket 02).

The original recording stays a single R2 object. Long audio is normalized to
mono 16 kHz / 64 kbps MP3 and split into byte-bounded local segments; the
worker removes the whole temp directory on success and on failure.

The planner is pure so the byte-cap math is testable without ffmpeg: a test
can assert that the computed ``-segment_time`` follows the configured chunk
size, and inject a runner that writes deterministic files.
"""

import asyncio
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from app.core.transcription_errors import AudioChunkTooLarge, AudioSplitError

#: Output bitrate of the normalized chunks; segment duration is derived from it.
CHUNK_BITRATE = 64_000


@dataclass(frozen=True)
class Chunk:
    path: Path
    # Measured timeline position (sum of preceding chunk durations), not
    # index * segment_time: the segment muxer cuts on real frame boundaries,
    # so the planned window drifts from the audio over a long recording.
    start_seconds: float
    duration_seconds: float | None = None


def segment_seconds(chunk_bytes: int, *, safety: float = 0.95) -> int:
    """Whole seconds of 64 kbps audio that fit under ``chunk_bytes``.

    The safety factor absorbs container/encoder overhead; the caller still
    verifies every produced file, so an unexpected overshoot is a specific
    ``audio_chunk_too_large`` failure rather than a provider 413.
    """
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be positive")
    seconds = int(chunk_bytes * 8 / CHUNK_BITRATE * safety)
    return max(1, seconds)


def build_ffmpeg_args(source: Path, out_dir: Path, seconds: int, ffmpeg_bin: str) -> list[str]:
    return [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        f"{CHUNK_BITRATE // 1000}k",
        "-f",
        "segment",
        "-segment_time",
        str(seconds),
        "-reset_timestamps",
        "1",
        str(out_dir / "chunk-%05d.mp3"),
    ]


def _run_ffmpeg(args: list[str]) -> None:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AudioSplitError(result.stderr.strip() or "ffmpeg failed")


Runner = Callable[[list[str]], Awaitable[None]]
DurationProbe = Callable[[Path], Awaitable[float | None]]


def _probe_duration_sync(path: Path, ffprobe_bin: str) -> float | None:
    try:
        result = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None


async def _probe_duration(path: Path, ffprobe_bin: str) -> float | None:
    return await asyncio.to_thread(_probe_duration_sync, path, ffprobe_bin)


async def split_audio(
    source: Path,
    out_dir: Path,
    *,
    chunk_bytes: int,
    safety: float = 0.95,
    ffmpeg_bin: str = "ffmpeg",
    runner: Runner | None = None,
    ffprobe_bin: str = "ffprobe",
    duration_probe: DurationProbe | None = None,
) -> list[Chunk]:
    """Normalize + split ``source``; every chunk is guaranteed under the cap.

    Chunk offsets are the sum of measured chunk durations (ffprobe). Only
    when a duration cannot be measured (e.g. a fake runner in tests) does the
    offset fall back to the planned segment window.
    """
    seconds = segment_seconds(chunk_bytes, safety=safety)
    args = build_ffmpeg_args(source, out_dir, seconds, ffmpeg_bin)
    run = runner or (lambda a: asyncio.to_thread(_run_ffmpeg, a))
    await run(args)

    probe = duration_probe or (lambda p: _probe_duration(p, ffprobe_bin))
    files = sorted(out_dir.glob("chunk-*.mp3"))
    if not files:
        raise AudioSplitError("ffmpeg produced no chunks")
    chunks: list[Chunk] = []
    offset = 0.0
    for path in files:
        if path.stat().st_size > chunk_bytes:
            raise AudioChunkTooLarge(path.name)
        try:
            duration = await probe(path)
        except Exception:
            duration = None
        chunks.append(
            Chunk(
                path=path,
                start_seconds=offset,
                duration_seconds=duration if duration and duration > 0 else None,
            )
        )
        offset += duration if duration and duration > 0 else float(seconds)
    return chunks
