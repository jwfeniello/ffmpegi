"""Read media facts with ffprobe."""
from __future__ import annotations
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from timeparse import fmt_time

_IMAGE_CODECS = {'png', 'mjpeg', 'bmp', 'webp', 'tiff', 'jpegls', 'jpeg2000'}


@dataclass
class MediaInfo:
    path: Path
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    has_video: bool = False
    has_audio: bool = False
    has_subs: bool = False
    is_image: bool = False
    video_codec: str | None = None
    audio_codec: str | None = None
    audio_rate: int | None = None
    audio_channels: int | None = None
    bitrate_kbps: int | None = None
    size_bytes: int | None = None
    format_name: str | None = None
    subtitle_codecs: tuple = ()


def _ratio(value: str | None) -> float | None:
    if not value:
        return None
    try:
        if '/' in value:
            num, den = value.split('/')
            return float(num) / float(den) if float(den) else None
        return float(value)
    except ValueError:
        return None


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def probe(path: Path) -> MediaInfo | None:
    """MediaInfo for path, or None if ffprobe is missing or can't read it."""
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-print_format', 'json',
             '-show_format', '-show_streams', str(path)],
            capture_output=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout.decode('utf-8', 'replace'))
    except ValueError:
        return None

    # ffprobe exits happily on some junk files, just with nothing in them.
    if not data.get('streams'):
        return None

    fmt = data.get('format', {})
    info = MediaInfo(
        path=path,
        duration=_float(fmt.get('duration')),
        format_name=fmt.get('format_name'),
    )
    bit_rate = _float(fmt.get('bit_rate'))
    if bit_rate:
        info.bitrate_kbps = int(bit_rate / 1000)
    size = _float(fmt.get('size'))
    if size is not None:
        info.size_bytes = int(size)

    subtitle_codecs = []
    for stream in data.get('streams', []):
        kind = stream.get('codec_type')
        if kind == 'video':
            # Cover art inside an mp3 shows up as a video stream, but isn't one.
            if stream.get('disposition', {}).get('attached_pic'):
                continue
            if info.has_video:
                continue
            info.has_video = True
            info.video_codec = stream.get('codec_name')
            info.width = stream.get('width')
            info.height = stream.get('height')
            info.fps = _ratio(stream.get('avg_frame_rate')) or _ratio(stream.get('r_frame_rate'))
            if info.video_codec in _IMAGE_CODECS and (
                info.duration is None or 'image' in (info.format_name or '') or '_pipe' in (info.format_name or '')
            ):
                info.is_image = True
        elif kind == 'audio' and not info.has_audio:
            info.has_audio = True
            info.audio_codec = stream.get('codec_name')
            rate = _float(stream.get('sample_rate'))
            info.audio_rate = int(rate) if rate else None
            info.audio_channels = stream.get('channels')
        elif kind == 'subtitle':
            info.has_subs = True
            subtitle_codecs.append(stream.get('codec_name'))
    info.subtitle_codecs = tuple(subtitle_codecs)
    return info


def format_size(size_bytes: float) -> str:
    size = float(size_bytes)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{size:.0f} {unit}' if unit in ('B', 'KB') else f'{size:.1f} {unit}'
        size /= 1024
    return f'{size:.1f} GB'


def describe_media(info: MediaInfo) -> str:
    """Multi-line summary for `ffmpegi info clip.mp4`."""
    lines = [str(info.path)]

    def row(label: str, value) -> None:
        if value not in (None, ''):
            lines.append(f'  {label:<11}{value}')

    if info.size_bytes is not None:
        row('Size', format_size(info.size_bytes))
    if info.duration is not None:
        row('Duration', f'{fmt_time(round(info.duration, 1))} ({info.duration:.2f}s)')
    if info.has_video:
        fps = f'{info.fps:.2f}'.rstrip('0').rstrip('.') + ' fps' if info.fps else None
        picture = ', '.join(x for x in (
            f'{info.width}x{info.height}' if info.width else None, info.video_codec, fps,
        ) if x)
        row('Image' if info.is_image else 'Video', picture)
    if info.has_audio:
        channels = {1: 'mono', 2: 'stereo'}.get(info.audio_channels or 0, f'{info.audio_channels} channels')
        rate = f'{info.audio_rate / 1000:g} kHz' if info.audio_rate else None
        row('Audio', ', '.join(x for x in (info.audio_codec, rate, channels) if x))
    if info.subtitle_codecs:
        row('Subtitles', ', '.join(c or 'unknown' for c in info.subtitle_codecs))
    if info.bitrate_kbps:
        row('Bitrate', f'{info.bitrate_kbps} kbps')
    return '\n'.join(lines)
