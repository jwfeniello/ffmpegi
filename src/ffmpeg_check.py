from __future__ import annotations
import platform
import re
import shutil
import subprocess


def _install_hint() -> str:
    system = platform.system()
    if system == 'Darwin':
        return 'brew install ffmpeg'
    if system == 'Linux':
        return 'sudo apt install ffmpeg (or your distro\'s equivalent)'
    return 'winget install Gyan.FFmpeg'


def check_ffmpeg() -> None:
    missing = [t for t in ('ffmpeg', 'ffprobe') if not shutil.which(t)]
    if missing:
        tools = ' and '.join(missing)
        raise SystemExit(
            f"{tools} not found. Install with: {_install_hint()}"
        )


def check_ytdlp() -> None:
    if not shutil.which('yt-dlp'):
        raise SystemExit(
            "yt-dlp not found. Install: pip install yt-dlp"
        )


# First encoder that actually starts wins, in order of how common the hardware is.
_GPU_PROBES: list[tuple[str, str]] = [
    ('nvidia', 'h264_nvenc'),
    ('apple', 'h264_videotoolbox'),
    ('intel', 'h264_qsv'),
    ('amd', 'h264_amf'),
]


def _encoders_built_in() -> set[str]:
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    return set(re.findall(r'^\s*V\S*\s+(\S+)', result.stdout.decode('utf-8', 'replace'), re.M))


def detect_gpu() -> str | None:
    """Which GPU encoder works here.  Being compiled in proves nothing, so each
    candidate encodes a few blank frames first."""
    available = _encoders_built_in()
    for vendor, encoder in _GPU_PROBES:
        if encoder not in available:
            continue
        try:
            result = subprocess.run(
                ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                 '-i', 'color=c=black:s=320x240:d=0.2', '-c:v', encoder, '-f', 'null', '-'],
                capture_output=True, timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            return vendor
    return None
