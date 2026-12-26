from __future__ import annotations
import dataclasses
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from models import EditPlan
from compute import compute_video_bitrate


# Preset → (container, video_codec, audio_codec).
# When a preset is active these values always win, regardless of input container.
PRESET_OUTPUT: dict[str, tuple[str, str, str]] = {
    'discord':       ('mp4', 'libx264', 'aac'),
    'discord_nitro': ('mp4', 'libx264', 'aac'),
    'youtube':       ('mp4', 'libx264', 'aac'),
    'mobile':        ('mp4', 'libx264', 'aac'),
    'twitter':       ('mp4', 'libx264', 'aac'),
    'instagram':     ('mp4', 'libx264', 'aac'),
    'whatsapp':      ('mp4', 'libx264', 'aac'),
    'telegram':      ('mp4', 'libx264', 'aac'),
    'email':         ('mp4', 'libx264', 'aac'),
    'reddit':        ('mp4', 'libx264', 'aac'),
    'tiktok':        ('mp4', 'libx264', 'aac'),
}

# Upload limits and sensible caps per preset.  Only limits a preset really has are set.
PRESET_LIMITS: dict[str, dict] = {
    'discord':       {'size_mb': 10},
    'discord_nitro': {'size_mb': 500},
    'whatsapp':      {'size_mb': 16, 'max_height': 720},
    'email':         {'size_mb': 25, 'max_height': 720},
    'telegram':      {'size_mb': 2000},
    'twitter':       {'size_mb': 512, 'max_height': 1080},
    'instagram':     {'size_mb': 1000, 'max_height': 1080},
    'tiktok':        {'size_mb': 287, 'max_height': 1080},
    'reddit':        {'size_mb': 1000, 'max_height': 1080},
    'mobile':        {'max_height': 720},
    'youtube':       {},
}

_VIDEO_CODECS: dict[str, str] = {
    'mp4': 'libx264', 'mkv': 'libx264', 'mov': 'libx264', 'm4v': 'libx264',
    'webm': 'libvpx-vp9', 'avi': 'mpeg4', 'flv': 'libx264', 'wmv': 'wmv2',
    'ts': 'libx264', 'mts': 'libx264', 'm2ts': 'libx264', 'mpg': 'mpeg2video',
    'mpeg': 'mpeg2video', '3gp': 'libx264', 'ogv': 'libtheora',
}
_AUDIO_CODECS: dict[str, str] = {
    'mp4': 'aac', 'mkv': 'aac', 'mov': 'aac', 'm4v': 'aac',
    'webm': 'libopus', 'avi': 'libmp3lame', 'flv': 'aac', 'wmv': 'wmav2',
    'ts': 'aac', 'mts': 'aac', 'm2ts': 'aac', 'mpg': 'mp2', 'mpeg': 'mp2',
    '3gp': 'aac', 'ogv': 'libvorbis',
}
_AUDIO_EXTRACT_CODECS: dict[str, str] = {
    'mp3': 'libmp3lame', 'wav': 'pcm_s16le', 'm4a': 'aac',
    'aac': 'aac', 'flac': 'flac', 'ogg': 'libvorbis', 'opus': 'libopus',
    'wma': 'wmav2', 'aiff': 'pcm_s16be', 'aif': 'pcm_s16be', 'ac3': 'ac3',
}
# Default audio quality when nothing is asked for: (normal, high, low).
# A string is a bitrate in kbps; a tuple is a raw option and value.
_AUDIO_QUALITY: dict[str, tuple] = {
    'libmp3lame': (('-q:a', '2'), '320', ('-q:a', '6')),
    'aac': ('192', '256', '96'),
    'libvorbis': (('-q:a', '5'), ('-q:a', '8'), ('-q:a', '2')),
    'libopus': ('128', '192', '64'),
    'wmav2': ('192', '256', '96'),
    'ac3': ('192', '384', '128'),
}
_RES_HEIGHT: dict[str, int] = {
    '144p': 144, '240p': 240, '360p': 360, '480p': 480,
    '720p': 720, '1080p': 1080, '1440p': 1440, '2160p': 2160, '4320p': 4320,
}

_ENCODERS: dict[str, dict[str | None, str]] = {
    'h264': {None: 'libx264', 'nvidia': 'h264_nvenc', 'amd': 'h264_amf', 'intel': 'h264_qsv', 'apple': 'h264_videotoolbox'},
    'h265': {None: 'libx265', 'nvidia': 'hevc_nvenc', 'amd': 'hevc_amf', 'intel': 'hevc_qsv', 'apple': 'hevc_videotoolbox'},
    'vp9': {None: 'libvpx-vp9', 'intel': 'vp9_qsv'},
    'av1': {None: 'libsvtav1', 'nvidia': 'av1_nvenc', 'amd': 'av1_amf', 'intel': 'av1_qsv'},
    'prores': {None: 'prores_ks'},
}
_ENCODER_FAMILY = {enc: family for family, encs in _ENCODERS.items() for enc in encs.values()}

# (high, normal, low, smallest) on each encoder's own quality scale.
_QUALITY_SCALE: dict[str, tuple[int, int, int, int]] = {
    'libx264': (18, 23, 28, 34), 'libx265': (20, 26, 31, 36),
    'libvpx-vp9': (24, 32, 38, 46), 'libsvtav1': (24, 32, 40, 48),
    'nvenc': (19, 25, 30, 36), 'amf': (19, 25, 30, 36), 'qsv': (20, 25, 30, 36),
    'videotoolbox': (75, 60, 45, 30), 'legacy': (3, 5, 8, 12),
}
_LEGACY_ENCODERS = {'mpeg4', 'wmv2', 'mpeg2video', 'libtheora'}
_TWO_PASS_ENCODERS = {'libx264', 'libvpx-vp9'}

_OVERLAY_XY: dict[str, str] = {
    'top left': '20:20', 'top right': 'W-w-20:20', 'bottom left': '20:H-h-20',
    'bottom right': 'W-w-20:H-h-20', 'top': '(W-w)/2:20', 'bottom': '(W-w)/2:H-h-20',
    'left': '20:(H-h)/2', 'right': 'W-w-20:(H-h)/2', 'center': '(W-w)/2:(H-h)/2',
}
_TEXT_XY: dict[str, str] = {
    'top left': 'x=40:y=40', 'top right': 'x=w-text_w-40:y=40',
    'bottom left': 'x=40:y=h-text_h-40', 'bottom right': 'x=w-text_w-40:y=h-text_h-40',
    'top': 'x=(w-text_w)/2:y=40', 'bottom': 'x=(w-text_w)/2:y=h-text_h-40',
    'left': 'x=40:y=(h-text_h)/2', 'right': 'x=w-text_w-40:y=(h-text_h)/2',
    'center': 'x=(w-text_w)/2:y=(h-text_h)/2',
}
# Below this many bits per pixel, H.264 turns to mush: better to lower the resolution.
_MIN_BITS_PER_PIXEL = 0.035
_RESOLUTION_LADDER = (2160, 1440, 1080, 720, 540, 480, 360, 240, 144)
# Bitrate targets land a little over; aim low and let the retry catch the rest.
_SIZE_SAFETY = 0.97


def build_ytdlp_args(
    plan: EditPlan, output_dir: Path, output_template: str | None = None,
) -> list[str]:
    """Build a yt-dlp argv list from an EditPlan.

    Side-effect: clears plan.trim_start / plan.trim_end when a download
    section is emitted, so the subsequent ffmpeg pass does not re-trim.
    """
    assert plan.download_url, "build_ytdlp_args called without download_url"
    args: list[str] = ['yt-dlp']

    # Quality / format selection
    if plan.download_audio_only:
        args.append('-x')
        if plan.download_audio_format:
            args += ['--audio-format', plan.download_audio_format]
    elif plan.download_quality in ('best', None):
        args += ['-f', 'bestvideo+bestaudio/best']
    elif plan.download_quality == 'worst':
        args += ['-f', 'worst']
    elif plan.download_quality and plan.download_quality.endswith('p'):
        h = plan.download_quality[:-1]
        # The bare /best means a site without that quality still gives you something.
        args += ['-f', f'bestvideo[height<={h}]+bestaudio/best[height<={h}]/best']

    # Container remux
    if plan.download_format and not plan.download_audio_only:
        args += ['--merge-output-format', plan.download_format]
        args += ['--remux-video', plan.download_format]

    # Section download (consumes trim so ffmpeg doesn't re-trim)
    if plan.trim_start is not None or plan.trim_end is not None:
        start = plan.trim_start or 0.0
        end_str = f'{plan.trim_end:.3f}' if plan.trim_end is not None else 'inf'
        args += ['--download-sections', f'*{start:.3f}-{end_str}']
        plan.trim_start = None
        plan.trim_end = None

    # Subtitles
    if plan.download_subs:
        if plan.download_sub_auto:
            args.append('--write-auto-subs')
        else:
            args.append('--write-subs')
        lang = plan.download_sub_lang or 'en'
        args += ['--sub-langs', lang, '--convert-subs', 'srt']

    # Playlist behaviour
    if plan.download_playlist is True:
        args.append('--yes-playlist')
    elif plan.download_playlist is False:
        args.append('--no-playlist')

    # Extras
    if plan.download_thumbnail:
        args += ['--embed-thumbnail', '--write-thumbnail']
    if plan.download_metadata:
        args.append('--embed-metadata')

    # Output template
    args += ['-o', output_template or str(output_dir / '%(title)s.%(ext)s')]

    # Capture final filepath on stdout; a machine-readable progress line drives our own bar
    args += [
        '--print', 'after_move:%(filepath)s', '--progress', '--newline', '--no-simulate',
        '--progress-template',
        'download:ffmpegi-dl|%(progress.downloaded_bytes)s|%(progress.total_bytes)s'
        '|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s',
    ]

    args.append(plan.download_url)
    return args


def get_video_duration(path: Path) -> float:
    """Call ffprobe to get duration in seconds."""
    result = subprocess.run(
        [
            'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1', str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _num(value: float) -> str:
    """Compact number for filter arguments: 2 not 2.0, 0.333 not 0.33333333."""
    return f'{value:.3f}'.rstrip('0').rstrip('.')


def _even(value: int) -> int:
    return value - value % 2


def _info(media: list | None, index: int = 0):
    return media[index] if media and index < len(media) else None


def _add_warning(plan: EditPlan, message: str) -> None:
    if message not in plan.warnings:
        plan.warnings.append(message)


def filter_escape(value: str) -> str:
    """Escape text for use as a filter option inside a filtergraph.

    Two levels: the option parser sees ':' and quotes, then the graph parser
    sees backslashes, quotes, brackets, commas and semicolons.
    """
    level1 = value.replace('\\', '\\\\').replace(':', '\\:').replace("'", "\\'")
    out = []
    for ch in level1:
        if ch in "\\'[],;":
            out.append('\\')
        out.append(ch)
    return ''.join(out)


def _filter_path(path: Path) -> str:
    return filter_escape(str(path).replace('\\', '/'))


def _font_option() -> str:
    """drawtext needs a font; Windows builds often have no fontconfig to find one."""
    if sys.platform == 'win32':
        return "fontfile='C\\:/Windows/Fonts/arial.ttf':"
    return ''


# ---------------------------------------------------------------------------
# Durations
# ---------------------------------------------------------------------------

def _source_duration(plan: EditPlan, video_duration: float | None, media: list | None) -> float | None:
    if video_duration:
        return video_duration
    info = _info(media)
    return info.duration if info else None


def output_duration(
    plan: EditPlan, video_duration: float | None = None, media: list | None = None,
) -> float | None:
    """How long the output will be, or None if that can't be known."""
    if plan.screenshot:
        return None
    if plan.still_image:
        audio = _info(media, 1)
        return audio.duration if audio else None
    if len(plan.inputs) > 1:
        if not media or any(m is None or not m.duration for m in media):
            return None
        total = sum(m.duration for m in media)
        if plan.crossfade:
            total -= plan.crossfade * (len(plan.inputs) - 1)
        return total

    dur = _source_duration(plan, video_duration, media)
    if plan.loop_duration:
        return plan.loop_duration
    if plan.trim_start is not None or plan.trim_end is not None:
        start = plan.trim_start or 0.0
        end = plan.trim_end if plan.trim_end is not None else dur
        if end is None:
            return None
        if dur is not None:
            end = min(end, dur)
        dur = max(0.0, end - start)
    if dur is None:
        return None
    for a, b in plan.delete_ranges:
        dur -= max(0.0, b - a)
    if plan.loop_count:
        dur *= plan.loop_count
    if plan.speed:
        dur /= plan.speed
    return max(0.0, dur)


# ---------------------------------------------------------------------------
# Size targets
# ---------------------------------------------------------------------------

def size_target_mb(
    plan: EditPlan, video_duration: float | None = None, media: list | None = None,
) -> float | None:
    """The size the output has to fit, or None.  A preset's limit only counts when
    the source is anywhere near it: no point starving a 5 MB clip of a 1 GB budget."""
    if plan.target_filesize_mb is not None:
        return plan.target_filesize_mb
    info = _info(media)
    if plan.target_size_pct is not None:
        if info and info.size_bytes:
            return info.size_bytes / (1024 ** 2) * plan.target_size_pct / 100
        return None
    limit = PRESET_LIMITS.get(plan.target_preset or '', {}).get('size_mb')
    if limit is None:
        return None
    if info and info.size_bytes and info.duration:
        out_dur = output_duration(plan, video_duration, media) or info.duration
        estimate = info.size_bytes / (1024 ** 2) * (out_dur / info.duration)
        if estimate < limit * 0.8:
            return None
    return float(limit)


def _audio_budget_kbps(total_kbps: float, has_audio: bool) -> int:
    if not has_audio:
        return 0
    if total_kbps >= 800:
        return 128
    if total_kbps >= 300:
        return 96
    if total_kbps >= 120:
        return 64
    return 32


def _size_settings(
    plan: EditPlan, target_mb: float, out_dur: float, media: list | None, size_scale: float,
) -> tuple[int, int, int | None]:
    """(video_kbps, audio_kbps, height to scale to or None) for a size target."""
    info = _info(media)
    has_audio = not plan.mute and (info.has_audio if info else True)
    mb = target_mb * size_scale * _SIZE_SAFETY
    total_kbps = mb * 8192 / out_dur
    audio_kbps = _audio_budget_kbps(total_kbps, has_audio)
    video_kbps = compute_video_bitrate(mb, out_dur, audio_kbps)

    if total_kbps < audio_kbps + 50:
        _add_warning(plan, f"{target_mb:g} MB is too small for {out_dur:.0f}s of video, so the result will be over.")

    # Never spend more than the source did: "under 25 mb" must not inflate a 3 MB clip.
    if info and info.bitrate_kbps:
        video_kbps = min(video_kbps, max(100, info.bitrate_kbps - audio_kbps))

    return video_kbps, audio_kbps, _height_for_bitrate(plan, video_kbps, info)


def _height_for_bitrate(plan: EditPlan, video_kbps: int, info) -> int | None:
    """A lower resolution when the bitrate can't carry the source's."""
    has_size = (
        plan.target_resolution or plan.target_width or plan.target_height
        or plan.target_scale_pct or plan.crop_w or plan.crop_aspect or plan.rotate in (90, 270)
    )
    if has_size or not info or not info.width or not info.height:
        return None
    fps = plan.fps or info.fps or 30
    aspect = info.width / info.height
    for height in _RESOLUTION_LADDER:
        if height > info.height:
            continue
        pixels = height * height * aspect
        if video_kbps * 1000 / (pixels * fps) >= _MIN_BITS_PER_PIXEL:
            if height == info.height:
                return None
            _add_warning(plan, f"Scaling down to {height}p so it still looks decent at {video_kbps} kbps.")
            return height
    return 144 if info.height > 144 else None


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

def _atempo_chain(speed: float) -> list[str]:
    """atempo only takes 0.5–2 per instance on older FFmpeg, so chain it."""
    parts: list[str] = []
    remaining = speed
    while remaining > 2.0:
        parts.append('atempo=2.0')
        remaining /= 2.0
    while remaining < 0.5:
        parts.append('atempo=0.5')
        remaining /= 0.5
    parts.append(f'atempo={_num(remaining)}')
    return parts


def _shifted_ranges(plan: EditPlan) -> list[tuple[float, float]]:
    """delete_ranges on the timeline ffmpeg sees, which starts at trim_start."""
    start = plan.trim_start or 0.0
    return [(max(0.0, a - start), max(0.0, b - start)) for a, b in plan.delete_ranges]


def _between(ranges: list[tuple[float, float]]) -> str:
    return '+'.join(f'between(t,{_num(a)},{_num(b)})' for a, b in ranges)


def _crop_filter(plan: EditPlan) -> str | None:
    if plan.crop_edges:
        edges = plan.crop_edges
        left, right = edges.get('left', 0), edges.get('right', 0)
        top, bottom = edges.get('top', 0), edges.get('bottom', 0)
        return f'crop=iw-{left + right}:ih-{top + bottom}:{left}:{top}'
    if plan.crop_aspect:
        w_r, h_r = (int(x) for x in plan.crop_aspect.split(':'))
        # Center-crop to aspect ratio: keep full height, clip width (or vice-versa).
        # Rounded to even, which every common encoder requires.
        return (
            f'crop=trunc(if(gt(iw/ih\\,{w_r}/{h_r})\\,ih*{w_r}/{h_r}\\,iw)/2)*2:'
            f'trunc(if(gt(iw/ih\\,{w_r}/{h_r})\\,ih\\,iw*{h_r}/{w_r})/2)*2'
        )
    if plan.crop_w or plan.crop_h:
        cw = str(_even(plan.crop_w)) if plan.crop_w else 'iw'
        ch = str(_even(plan.crop_h)) if plan.crop_h else 'ih'
        anchor = plan.crop_anchor or ''
        if plan.crop_x is not None:
            cx = str(plan.crop_x)
        elif 'left' in anchor:
            cx = '0'
        elif 'right' in anchor:
            cx = 'iw-ow'
        else:
            cx = '(iw-ow)/2'
        if plan.crop_y is not None:
            cy = str(plan.crop_y)
        elif 'top' in anchor:
            cy = '0'
        elif 'bottom' in anchor:
            cy = 'ih-oh'
        else:
            cy = '(ih-oh)/2'
        return f'crop={cw}:{ch}:{cx}:{cy}'
    return None


def _scale_filters(plan: EditPlan, auto_height: int | None) -> list[str]:
    if plan.target_resolution:
        h = _RES_HEIGHT.get(plan.target_resolution, 720)
        return [f'scale=-2:{h}']
    if plan.target_width and plan.target_height:
        w, h = _even(plan.target_width), _even(plan.target_height)
        if plan.stretch:
            return [f'scale={w}:{h}']
        # Exactly WxH, without squashing the picture when the shapes differ.
        return [f'scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2']
    if plan.target_width:
        return [f'scale={_even(plan.target_width)}:-2']
    if plan.target_height:
        return [f'scale=-2:{_even(plan.target_height)}']
    if plan.target_scale_pct is not None:
        f = plan.target_scale_pct / 100.0
        return [f'scale=trunc(iw*{f:.4f}/2)*2:trunc(ih*{f:.4f}/2)*2']
    if auto_height:
        return [f'scale=-2:{auto_height}']
    max_h = PRESET_LIMITS.get(plan.target_preset or '', {}).get('max_height')
    if max_h:
        # Never upscale: min(ih) keeps a smaller source as it is.
        return [f'scale=-2:trunc(min({max_h}\\,ih)/2)*2']
    return []


def _pad_filter(plan: EditPlan) -> str | None:
    if not plan.pad_aspect:
        return None
    w_r, h_r = (int(x) for x in plan.pad_aspect.split(':'))
    return (
        f'pad=trunc(max(iw\\,ih*{w_r}/{h_r})/2)*2:trunc(max(ih\\,iw*{h_r}/{w_r})/2)*2:'
        f'(ow-iw)/2:(oh-ih)/2'
    )


def _video_filters(
    plan: EditPlan, out_dur: float | None, auto_height: int | None = None,
) -> list[str]:
    vf: list[str] = []

    # Fix the source first
    if plan.deinterlace:
        vf.append('yadif')
    if plan.stabilize:
        vf.append('deshake')
    if plan.denoise in ('video', 'both'):
        vf.append('hqdn3d')

    # Geometry: orientation, then crop, then scale, so sizes mean what they say
    if plan.rotate == 90:
        vf.append('transpose=1')
    elif plan.rotate == 180:
        vf.append('transpose=1,transpose=1')
    elif plan.rotate == 270:
        vf.append('transpose=2')
    if plan.flip_h:
        vf.append('hflip')
    if plan.flip_v:
        vf.append('vflip')
    crop = _crop_filter(plan)
    if crop:
        vf.append(crop)
    vf += _scale_filters(plan, auto_height)
    pad = _pad_filter(plan)
    if pad:
        vf.append(pad)

    # Look
    eq = []
    if plan.brightness is not None:
        eq.append(f'brightness={_num(plan.brightness)}')
    if plan.contrast is not None:
        eq.append(f'contrast={_num(plan.contrast)}')
    if plan.saturation is not None:
        eq.append(f'saturation={_num(plan.saturation)}')
    if eq:
        vf.append('eq=' + ':'.join(eq))
    if plan.grayscale:
        vf.append('hue=s=0')
    if plan.sepia:
        vf.append('colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131')
    if plan.invert:
        vf.append('negate')
    if plan.sharpen:
        vf.append('unsharp=5:5:1.0')
    if plan.blur:
        vf.append('gblur=sigma=6')

    # Overlays.  -ss before -i resets timestamps, so subtitles need the real time back.
    if plan.subtitle_mode == 'burn' and plan.subtitle_file:
        sub = f'subtitles={_filter_path(plan.subtitle_file)}'
        if plan.trim_start:
            sub = f'setpts=PTS+{_num(plan.trim_start)}/TB,{sub},setpts=PTS-{_num(plan.trim_start)}/TB'
        vf.append(sub)
    if plan.overlay_text:
        where = _TEXT_XY.get(plan.overlay_pos or 'bottom', _TEXT_XY['bottom'])
        vf.append(
            f"drawtext={_font_option()}text={filter_escape(plan.overlay_text.replace('%', chr(92) + '%'))}:"
            f'fontcolor=white:fontsize=h/14:box=1:boxcolor=black@0.5:boxborderw=12:{where}'
        )

    # Time
    if plan.delete_ranges:
        vf.append(f"select='not({_between(_shifted_ranges(plan))})',setpts=N/FRAME_RATE/TB")
    if plan.reverse:
        vf.append('reverse')
    if plan.speed:
        vf.append(f'setpts=PTS/{_num(plan.speed)}')
    if plan.fps:
        vf.append(f'fps={_num(plan.fps)}')
    if plan.fade_in:
        vf.append(f'fade=t=in:st=0:d={_num(plan.fade_in)}')
    if plan.fade_out and out_dur:
        vf.append(f'fade=t=out:st={_num(max(0.0, out_dur - plan.fade_out))}:d={_num(plan.fade_out)}')
    return vf


def _audio_filters(plan: EditPlan, out_dur: float | None) -> list[str]:
    af: list[str] = []
    if plan.trim_silence:
        af.append('silenceremove=start_periods=1:start_threshold=-50dB:stop_periods=-1:stop_threshold=-50dB:stop_duration=0.5')
    if plan.denoise in ('audio', 'both'):
        af.append('afftdn')
    if plan.delete_ranges:
        af.append(f"aselect='not({_between(_shifted_ranges(plan))})',asetpts=N/SR/TB")
    if plan.reverse:
        af.append('areverse')
    if plan.speed:
        af += _atempo_chain(plan.speed)
    if plan.volume is not None:
        af.append(f'volume={_num(plan.volume)}')
    if plan.volume_db is not None:
        af.append(f'volume={_num(plan.volume_db)}dB')
    if plan.normalize_audio:
        af.append('loudnorm')
    if plan.fade_in:
        af.append(f'afade=t=in:st=0:d={_num(plan.fade_in)}')
    if plan.fade_out and out_dur:
        af.append(f'afade=t=out:st={_num(max(0.0, out_dur - plan.fade_out))}:d={_num(plan.fade_out)}')
    return af


# ---------------------------------------------------------------------------
# Encoders
# ---------------------------------------------------------------------------

def resolve_video_encoder(plan: EditPlan, default: str) -> str:
    """Pick the encoder for a plan: explicit codec, then GPU, then the container's default."""
    family = plan.video_codec or _ENCODER_FAMILY.get(default)
    if family is None:
        return default
    hw = plan.hw_accel if plan.hw_accel != 'auto' else None
    encoders = _ENCODERS[family]
    if hw and hw not in encoders:
        _add_warning(plan, f"{hw} has no {family} encoder, so this runs on the CPU.")
    return encoders.get(hw, encoders[None])


def _scale_key(encoder: str) -> str | None:
    if encoder in _QUALITY_SCALE:
        return encoder
    for suffix in ('nvenc', 'amf', 'qsv', 'videotoolbox'):
        if encoder.endswith(suffix):
            return suffix
    if encoder in _LEGACY_ENCODERS:
        return 'legacy'
    return None


def _quality_value(plan: EditPlan, scale: tuple[int, int, int, int]) -> int | None:
    if plan.quality == 'high':
        return scale[0]
    if plan.quality == 'low':
        return scale[2]
    if plan.compress or plan.target_preset:
        if plan.compress_level == 'max':
            return scale[3]
        if plan.compress_level == 'light':
            return scale[1]
        if plan.compress:
            return scale[2]
        return scale[1]
    return None


def _quality_args(plan: EditPlan, encoder: str) -> list[str]:
    key = _scale_key(encoder)
    if key is None:
        return []
    value = plan.crf if plan.crf is not None else _quality_value(plan, _QUALITY_SCALE[key])
    if value is None:
        # Software encoders have sensible defaults.  GPU ones default to a flat 2 Mbps,
        # which is wasteful at 240p and awful at 4K, so they always get a quality target.
        if key not in ('nvenc', 'amf', 'qsv', 'videotoolbox'):
            return []
        value = _QUALITY_SCALE[key][1]
    if key in ('libx264', 'libx265', 'libsvtav1'):
        return ['-crf', str(value)]
    if key == 'libvpx-vp9':
        return ['-crf', str(value), '-b:v', '0']
    if key == 'nvenc':
        return ['-rc', 'vbr', '-cq', str(value), '-b:v', '0']
    if key == 'amf':
        return ['-rc', 'cqp', '-qp_i', str(value), '-qp_p', str(value)]
    if key == 'qsv':
        return ['-global_quality', str(value)]
    return ['-q:v', str(value)]  # videotoolbox and the legacy encoders


def _speed_args(plan: EditPlan, encoder: str) -> list[str]:
    fast = plan.encoder_speed == 'fast'
    if plan.encoder_speed is None:
        return []
    if encoder in ('libx264', 'libx265'):
        return ['-preset', 'veryfast' if fast else 'slow']
    if encoder.endswith('nvenc'):
        return ['-preset', 'p2' if fast else 'p6']
    if encoder == 'libsvtav1':
        return ['-preset', '10' if fast else '4']
    if encoder == 'libvpx-vp9':
        return ['-cpu-used', '5' if fast else '1']
    return []


def _video_encode_args(plan: EditPlan, ext: str, encoder: str, video_kbps: int | None) -> list[str]:
    args = ['-c:v', encoder]
    if video_kbps is not None:
        # Without a rate cap, x264 can land several times over on noisy clips.
        args += ['-b:v', f'{video_kbps}k', '-maxrate', f'{int(video_kbps * 1.2)}k', '-bufsize', f'{video_kbps * 2}k']
    elif plan.video_bitrate_kbps:
        args += ['-b:v', f'{plan.video_bitrate_kbps}k']
    else:
        args += _quality_args(plan, encoder)
    args += _speed_args(plan, encoder)
    if encoder == 'libvpx-vp9':
        args += ['-row-mt', '1']
    if _ENCODER_FAMILY.get(encoder) in ('h264', 'h265') and ext != 'webm':
        # 4:2:0 is the only thing phones, browsers and Discord all play.
        if _ENCODER_FAMILY[encoder] == 'h264' or plan.target_preset or plan.compress:
            args += ['-pix_fmt', 'yuv420p']
    if _ENCODER_FAMILY.get(encoder) == 'h265' and ext in ('mp4', 'mov', 'm4v'):
        args += ['-tag:v', 'hvc1']  # Apple players refuse HEVC without it
    return args


def _audio_quality_args(plan: EditPlan, encoder: str) -> list[str]:
    if plan.audio_bitrate_kbps:
        return ['-b:a', f'{plan.audio_bitrate_kbps}k']
    choices = _AUDIO_QUALITY.get(encoder)
    if not choices:
        return []
    choice = choices[{'high': 1, 'low': 2}.get(plan.quality or '', 0)]
    if isinstance(choice, tuple):
        return list(choice)
    return ['-b:a', f'{choice}k']


def _audio_shape_args(plan: EditPlan) -> list[str]:
    args: list[str] = []
    if plan.audio_channels:
        args += ['-ac', str(plan.audio_channels)]
    if plan.audio_sample_rate:
        args += ['-ar', str(plan.audio_sample_rate)]
    elif plan.normalize_audio:
        args += ['-ar', '48000']  # loudnorm upsamples to 192 kHz otherwise
    return args


def _faststart(ext: str) -> list[str]:
    return ['-movflags', '+faststart'] if ext in ('mp4', 'mov', 'm4v') else []


def _input_args(plan: EditPlan, input_path: Path | None, needs_input_duration: bool) -> list[str]:
    args: list[str] = []
    # Fast seek: -ss before -i
    if plan.trim_start is not None:
        args += ['-ss', str(plan.trim_start)]
    # Speed changes stretch the output, so the length to read has to be set on the input.
    if needs_input_duration and plan.trim_end is not None:
        args += ['-t', _num(plan.trim_end - (plan.trim_start or 0.0))]
    if input_path:
        args += ['-i', str(input_path)]
    # Duration after input (timestamps restart at -ss, so -to is a length here)
    if not needs_input_duration and plan.trim_end is not None:
        if plan.trim_start is not None:
            args += ['-to', str(plan.trim_end - plan.trim_start)]
        else:
            args += ['-to', str(plan.trim_end)]
    return args


# ---------------------------------------------------------------------------
# Command builders, one per output shape
# ---------------------------------------------------------------------------

def _build_merge(plan: EditPlan, output_path: Path, media: list | None, size_scale: float = 1.0) -> list[str]:
    args = ['ffmpeg', '-y', '-hide_banner']
    ext = output_path.suffix.lstrip('.').lower()

    if plan.stream_copy:
        # Concat demuxer: instant, but only works when every file has the same streams.
        with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8') as fh:
            for f in plan.inputs:
                escaped = str(Path(f).resolve()).replace('\\', '/').replace("'", "'\\''")
                fh.write(f"file '{escaped}'\n")
            list_path = fh.name
        return args + ['-f', 'concat', '-safe', '0', '-i', list_path, '-c', 'copy', str(output_path)]

    for f in plan.inputs:
        args += ['-i', str(f)]
    n = len(plan.inputs)
    infos = media if media and len(media) == n and all(media) else None

    audio_only = bool(infos) and not any(m.has_video for m in infos)
    any_audio = not infos or any(m.has_audio for m in infos)
    include_audio = any_audio and not plan.mute
    out_dur = output_duration(plan, None, media)
    graph: list[str] = []

    # Clips must match to be joined: fit everything to the first clip's frame and rate.
    v_labels = [f'[{i}:v]' for i in range(n)]
    needs_match = plan.crossfade is not None
    if infos and not audio_only:
        sizes = {(m.width, m.height) for m in infos}
        rates = {round(m.fps or 0, 2) for m in infos}
        needs_match = needs_match or len(sizes) > 1 or len(rates) > 1
        if needs_match:
            w, h = _even(infos[0].width), _even(infos[0].height)
            fps = _num(infos[0].fps or 30)
            for i in range(n):
                graph.append(
                    f'[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,'
                    f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[v{i}]'
                )
                v_labels[i] = f'[v{i}]'

    # A silent clip in the middle would stall the audio: give it a matching gap.
    a_labels = [f'[{i}:a]' for i in range(n)]
    if infos and include_audio:
        for i, m in enumerate(infos):
            if not m.has_audio:
                graph.append(f'anullsrc=r=48000:cl=stereo,atrim=0:{_num(m.duration or 0)}[a{i}]')
                a_labels[i] = f'[a{i}]'

    if plan.crossfade is not None and infos and not audio_only:
        d = plan.crossfade
        prev_v, prev_a = v_labels[0], a_labels[0]
        offset = 0.0
        for i in range(1, n):
            offset += (infos[i - 1].duration or 0) - d
            graph.append(f'{prev_v}{v_labels[i]}xfade=transition=fade:duration={_num(d)}:offset={_num(offset)}[vx{i}]')
            prev_v = f'[vx{i}]'
            if include_audio:
                graph.append(f'{prev_a}{a_labels[i]}acrossfade=d={_num(d)}[ax{i}]')
                prev_a = f'[ax{i}]'
        v_out, a_out = prev_v, prev_a
    else:
        streams = ''
        for i in range(n):
            if not audio_only:
                streams += v_labels[i]
            if include_audio:
                streams += a_labels[i]
        graph.append(
            f'{streams}concat=n={n}:v={0 if audio_only else 1}:a={1 if include_audio else 0}'
            + ('' if audio_only else '[v]') + ('[a]' if include_audio else '')
        )
        v_out, a_out = '[v]', '[a]'

    # Edits asked for alongside the merge apply to the joined result.
    vf = _video_filters(plan, out_dur) if not audio_only else []
    af = _audio_filters(plan, out_dur) if include_audio else []
    if vf:
        graph.append(f"{v_out}{','.join(vf)}[vout]")
        v_out = '[vout]'
    if af:
        graph.append(f"{a_out}{','.join(af)}[aout]")
        a_out = '[aout]'

    args += ['-filter_complex', ';'.join(graph)]
    if not audio_only:
        args += ['-map', v_out]
    if include_audio:
        args += ['-map', a_out]

    if audio_only:
        encoder = _AUDIO_EXTRACT_CODECS.get(ext, 'aac')
        args += ['-c:a', encoder] + _audio_quality_args(plan, encoder)
    else:
        video_kbps = audio_kbps = None
        target_mb = size_target_mb(plan, None, media)
        if target_mb is not None and out_dur:
            video_kbps, audio_kbps, _ = _size_settings(plan, target_mb, out_dur, None, size_scale)
        v_encoder = resolve_video_encoder(plan, _VIDEO_CODECS.get(ext, 'libx264'))
        args += _video_encode_args(plan, ext, v_encoder, video_kbps)
        if include_audio:
            a_encoder = _AUDIO_CODECS.get(ext, 'aac')
            args += ['-c:a', a_encoder]
            args += ['-b:a', f'{audio_kbps}k'] if audio_kbps else _audio_quality_args(plan, a_encoder)
        args += _faststart(ext)
    args.append(str(output_path))
    return args


def _build_still(plan: EditPlan, output_path: Path) -> list[str]:
    image, audio = plan.inputs[0], plan.inputs[1]
    return [
        'ffmpeg', '-y', '-hide_banner', '-loop', '1', '-framerate', '2', '-i', str(image), '-i', str(audio),
        '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2', '-c:v', 'libx264', '-tune', 'stillimage', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-b:a', '256k', '-shortest', '-movflags', '+faststart', str(output_path),
    ]


def _build_frames(plan: EditPlan, output_path: Path, video_duration: float | None, media: list | None) -> list[str]:
    args = ['ffmpeg', '-y', '-hide_banner']
    input_path = plan.inputs[0]
    vf = _video_filters(plan, None)
    quality = ['-q:v', '2'] if output_path.suffix.lower() in ('.jpg', '.jpeg') else []

    if plan.screenshot:
        at = plan.screenshot_at
        if at == -1.0:
            args += ['-sseof', '-1']
        else:
            if at is None:
                dur = _source_duration(plan, video_duration, media)
                at = min(1.0, dur * 0.1) if dur else 0.0
            args += ['-ss', _num(at)]
        args += ['-i', str(input_path)]
        if vf:
            args += ['-vf', ','.join(vf)]
        return args + ['-frames:v', '1', '-update', '1'] + quality + [str(output_path)]

    args += _input_args(plan, input_path, False)
    if plan.frames_every:
        vf.insert(0, f'fps=1/{_num(plan.frames_every)}')
    if vf:
        args += ['-vf', ','.join(vf)]
    return args + ['-fps_mode', 'vfr'] + quality + [str(output_path)]


def _build_gif(plan: EditPlan, output_path: Path, video_duration: float | None, media: list | None) -> list[str]:
    args = ['ffmpeg', '-y', '-hide_banner'] + _input_args(plan, plan.inputs[0], bool(plan.speed or plan.reverse))
    out_dur = output_duration(plan, video_duration, media)
    vf = _video_filters(plan, out_dur)
    fps, width = {'high': (20, 640), 'low': (10, 320)}.get(plan.quality or '', (15, 480))
    head = []
    if not plan.fps:
        head.append(f'fps={fps}')
    has_scale = plan.target_resolution or plan.target_width or plan.target_height or plan.target_scale_pct
    if not has_scale:
        head.append(f'scale={width}:-2:flags=lanczos')
    # A palette per GIF is what stops the banding GIFs are known for.
    chain = ','.join(vf + head + ['split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=5'])
    return args + ['-vf', chain, '-an', '-loop', '0', str(output_path)]


def _build_subtitle_extract(plan: EditPlan, output_path: Path) -> list[str]:
    codec = {'.srt': 'srt', '.vtt': 'webvtt', '.ass': 'ass'}.get(output_path.suffix.lower(), 'srt')
    return [
        'ffmpeg', '-y', '-hide_banner', '-i', str(plan.inputs[0]),
        '-map', '0:s:0', '-c:s', codec, str(output_path),
    ]


def _build_audio(
    plan: EditPlan, output_path: Path, video_duration: float | None, media: list | None, size_scale: float = 1.0,
) -> list[str]:
    needs_input_duration = bool(plan.speed or plan.reverse or plan.delete_ranges)
    args = ['ffmpeg', '-y', '-hide_banner']
    if plan.loop_count and plan.loop_count > 1:
        args += ['-stream_loop', str(plan.loop_count - 1)]
    elif plan.loop_duration:
        args += ['-stream_loop', '-1']
    args += _input_args(plan, plan.inputs[0] if plan.inputs else None, needs_input_duration)
    if plan.loop_duration:
        args += ['-t', _num(plan.loop_duration)]
    args.append('-vn')
    out_dur = output_duration(plan, video_duration, media)
    af = _audio_filters(plan, out_dur)
    if af:
        args += ['-af', ','.join(af)]
    ext = output_path.suffix.lstrip('.').lower()
    fmt = plan.audio_format or ext or 'mp3'
    codec = _AUDIO_EXTRACT_CODECS.get(fmt, 'libmp3lame')
    lossless = codec.startswith('pcm_') or codec == 'flac'
    target_mb = size_target_mb(plan, video_duration, media)
    wants_smaller = target_mb is not None or plan.compress
    if wants_smaller and lossless:
        _add_warning(plan, f"{fmt} is lossless, so its size can't be targeted. Convert to mp3 or m4a to shrink it.")
    if target_mb is not None and out_dur and not lossless:
        kbps = max(32, int(target_mb * size_scale * _SIZE_SAFETY * 8192 / out_dur))
        args += ['-c:a', codec, '-b:a', f'{kbps}k']
    elif plan.compress and not plan.quality and not lossless:
        args += ['-c:a', codec] + _audio_quality_args(dataclasses.replace(plan, quality='low'), codec)
    else:
        args += ['-c:a', codec] + _audio_quality_args(plan, codec)
    args += _audio_shape_args(plan)
    if ext == 'm4a':
        args += _faststart('mp4')
    args.append(str(output_path))
    return args


def _build_split(plan: EditPlan, output_path: Path, video_duration: float | None, media: list | None) -> list[str]:
    seconds = plan.split_seconds
    if seconds is None:
        dur = output_duration(plan, video_duration, media)
        if not dur:
            raise ValueError('split into parts needs the duration')
        seconds = dur / plan.split_parts
    ext = output_path.suffix.lstrip('.').lower()
    args = ['ffmpeg', '-y', '-hide_banner'] + _input_args(plan, plan.inputs[0], bool(plan.speed or plan.reverse))
    vf = _video_filters(plan, None)
    args += ['-map', '0:v?', '-map', '0:a?']
    if plan.stream_copy and not vf:
        args += ['-c', 'copy']  # Fast and lossless, but parts can only start on keyframes
    else:
        # A clip with few keyframes would otherwise come back as one long part.
        if vf:
            args += ['-vf', ','.join(vf)]
        encoder = resolve_video_encoder(plan, _VIDEO_CODECS.get(ext, 'libx264'))
        args += _video_encode_args(plan, ext, encoder, None)
        args += ['-force_key_frames', f'expr:gte(t,n_forced*{_num(seconds)})', '-c:a', _AUDIO_CODECS.get(ext, 'aac')]
    return args + ['-f', 'segment', '-segment_time', _num(seconds), '-reset_timestamps', '1', str(output_path)]


def build_ffmpeg_args(
    plan: EditPlan,
    output_path: Path,
    video_duration: float | None = None,
    media: list | None = None,
    size_scale: float = 1.0,
) -> list[str]:
    """Build an ffmpeg argv list from an EditPlan.

    Never builds a shell string -- always returns a list[str].
    audio_format=None defaults to 'mp3' for audio extraction.

    media holds a MediaInfo (or None) per plan input; with it the command can fit
    clips together and aim for a size.  size_scale tightens a size target on retries.
    """
    if plan.still_image:
        return _build_still(plan, output_path)
    if len(plan.inputs) > 1:
        return _build_merge(plan, output_path, media, size_scale)
    if plan.screenshot or plan.frames_every is not None:
        return _build_frames(plan, output_path, video_duration, media)
    if plan.subtitle_mode == 'extract':
        return _build_subtitle_extract(plan, output_path)

    info = _info(media)
    input_path = plan.inputs[0] if plan.inputs else None
    audio_only_input = bool(info) and not info.has_video
    if plan.extract_audio or audio_only_input:
        return _build_audio(plan, output_path, video_duration, media, size_scale)
    if plan.make_gif:
        return _build_gif(plan, output_path, video_duration, media)
    if plan.split_seconds or plan.split_parts:
        return _build_split(plan, output_path, video_duration, media)

    ext = output_path.suffix.lstrip('.').lower()
    if info and info.is_image:
        args = ['ffmpeg', '-y', '-hide_banner', '-i', str(input_path)]
        vf = _video_filters(plan, None)
        if vf:
            args += ['-vf', ','.join(vf)]
        return args + ['-frames:v', '1', '-update', '1', str(output_path)]

    dur = video_duration if video_duration else (info.duration if info else None)
    target_mb = size_target_mb(plan, dur, media)
    needs_probe = target_mb is not None or plan.fade_out or plan.split_parts
    if dur is None and needs_probe and input_path:
        try:
            dur = get_video_duration(input_path)
        except (OSError, subprocess.SubprocessError, ValueError):
            dur = None
    out_dur = output_duration(plan, dur, media)

    video_kbps: int | None = None
    audio_kbps: int | None = None
    auto_height: int | None = None
    if target_mb is not None and out_dur:
        video_kbps, audio_kbps, auto_height = _size_settings(plan, target_mb, out_dur, media, size_scale)

    vf = _video_filters(plan, out_dur, auto_height)
    af = [] if plan.mute else _audio_filters(plan, out_dur)

    # Input side
    args: list[str] = ['ffmpeg', '-y', '-hide_banner']
    if plan.loop_count and plan.loop_count > 1:
        args += ['-stream_loop', str(plan.loop_count - 1)]
    elif plan.loop_duration:
        args += ['-stream_loop', '-1']
    needs_input_duration = bool(plan.speed or plan.reverse or plan.delete_ranges)
    args += _input_args(plan, input_path, needs_input_duration)

    next_index = 1
    delay_index = sub_index = wm_index = music_index = None
    if plan.audio_delay is not None and input_path:
        args += ['-itsoffset', _num(plan.audio_delay), '-i', str(input_path)]
        delay_index, next_index = next_index, next_index + 1
    if plan.subtitle_mode == 'embed' and plan.subtitle_file:
        args += ['-i', str(plan.subtitle_file)]
        sub_index, next_index = next_index, next_index + 1
    if plan.watermark and plan.watermark_file:
        args += ['-i', str(plan.watermark_file)]
        wm_index, next_index = next_index, next_index + 1
    if plan.audio_mode and plan.audio_file:
        args += ['-i', str(plan.audio_file)]
        music_index, next_index = next_index, next_index + 1

    source_has_audio = info.has_audio if info else True
    mixing = plan.audio_mode == 'mix' and music_index is not None and source_has_audio

    # Copy whatever nothing needs to touch.
    size_or_format_change = bool(
        target_mb is not None or plan.compress or plan.quality or plan.crf or plan.video_codec
        or plan.video_bitrate_kbps or plan.target_preset or plan.target_format or plan.hw_accel
    )
    side_only = bool(
        plan.subtitle_mode in ('embed', 'remove') or plan.strip_metadata
        or plan.audio_mode or plan.audio_delay is not None
    )
    copy_video = (
        (plan.stream_copy or (side_only and not size_or_format_change))
        and not vf and wm_index is None
    )
    copy_audio = (
        (plan.stream_copy or (side_only and not size_or_format_change))
        and not af and not mixing and not plan.audio_mode
    )

    # Filters and stream selection
    if wm_index is not None or mixing:
        graph: list[str] = []
        v_map, a_map = '0:v', None
        if wm_index is not None:
            base = f"[0:v]{','.join(vf)}[base]" if vf else '[0:v]null[base]'
            graph.append(base)
            width = (info.width if info and info.width else None)
            scale = f'scale={int(width * 0.15)}:-1,' if width else ''
            graph.append(f'[{wm_index}:v]{scale}format=rgba,colorchannelmixer=aa=0.8[wm]')
            xy = _OVERLAY_XY.get(plan.overlay_pos or 'bottom right', _OVERLAY_XY['bottom right'])
            graph.append(f'[base][wm]overlay={xy}[v]')
            v_map = '[v]'
        elif vf:
            graph.append(f"[0:v]{','.join(vf)}[v]")
            v_map = '[v]'
        if mixing:
            head = f"[0:a]{','.join(af)}[a0]" if af else '[0:a]anull[a0]'
            graph.append(head)
            graph.append(f'[{music_index}:a]volume=0.35[a1]')
            graph.append('[a0][a1]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]')
            a_map = '[a]'
        args += ['-filter_complex', ';'.join(graph), '-map', v_map]
        if not plan.mute:
            if a_map:
                args += ['-map', a_map]
            elif music_index is not None:
                args += ['-map', f'{music_index}:a', '-shortest']
            elif delay_index is not None:
                args += ['-map', f'{delay_index}:a?']
            else:
                args += ['-map', '0:a?']
            if af and not mixing:
                args += ['-af', ','.join(af)]
    else:
        if music_index is not None and not mixing:
            args += ['-map', '0:v', '-map', f'{music_index}:a', '-shortest']
        elif delay_index is not None:
            args += ['-map', '0:v', '-map', f'{delay_index}:a?']
        elif sub_index is not None:
            args += ['-map', '0:v', '-map', '0:a?', '-map', f'{sub_index}:0']
        elif plan.subtitle_mode == 'remove' or plan.stream_copy:
            args += ['-map', '0']
        if vf:
            args += ['-vf', ','.join(vf)]
        if af:
            args += ['-af', ','.join(af)]

    if plan.subtitle_mode == 'remove':
        args += ['-sn']
    if plan.loop_duration:
        args += ['-t', _num(plan.loop_duration)]
    if plan.strip_metadata:
        args += ['-map_metadata', '-1']
    if plan.trim_start and (copy_video or copy_audio):
        args += ['-avoid_negative_ts', 'make_zero']

    # Video codec
    if plan.target_preset and plan.target_preset in PRESET_OUTPUT:
        _, default_v, default_a = PRESET_OUTPUT[plan.target_preset]
    else:
        fmt_key = plan.target_format or ext or 'mp4'
        default_v = _VIDEO_CODECS.get(fmt_key, 'libx264')
        default_a = _AUDIO_CODECS.get(fmt_key, 'aac')

    if copy_video:
        args += ['-c:v', 'copy']
    else:
        encoder = resolve_video_encoder(plan, default_v)
        args += _video_encode_args(plan, ext, encoder, video_kbps)

    # Audio codec
    if plan.mute:
        args.append('-an')
    elif copy_audio:
        args += ['-c:a', 'copy']
    else:
        args += ['-c:a', default_a]
        if audio_kbps:
            args += ['-b:a', f'{audio_kbps}k']
        elif target_mb is not None:
            args += ['-b:a', '128k']
        else:
            args += _audio_quality_args(plan, default_a)
        args += _audio_shape_args(plan)

    if sub_index is not None:
        args += ['-c:s', {'mp4': 'mov_text', 'mov': 'mov_text', 'm4v': 'mov_text', 'webm': 'webvtt'}.get(ext, 'srt')]

    if not copy_video or plan.stream_copy:
        args += _faststart(ext)

    args.append(str(output_path))
    return args


# ---------------------------------------------------------------------------
# Jobs: one or more ffmpeg runs for a plan
# ---------------------------------------------------------------------------

@dataclass
class Job:
    args: list[str]
    label: str
    duration: float | None   # expected output length, for the progress bar
    passlog: str | None = None
    temp_file: str | None = None


def _value_after(args: list[str], flag: str) -> str | None:
    return args[args.index(flag) + 1] if flag in args else None


def _two_pass(args: list[str], duration: float | None, label: str) -> list[Job]:
    """Split a bitrate-targeted command into two passes, which land far closer to the size."""
    fd_dir = tempfile.mkdtemp(prefix='ffmpegi_')
    passlog = str(Path(fd_dir) / 'pass')
    out = args[-1]
    body = args[:-1]

    first: list[str] = []
    skip = False
    for token in body:
        if skip:
            skip = False
            continue
        if token in ('-b:a', '-c:a', '-af', '-movflags', '-shortest'):
            skip = True
            continue
        first.append(token)
    first_pass = first + ['-pass', '1', '-passlogfile', passlog, '-an', '-f', 'null', '-']
    second_pass = body + ['-pass', '2', '-passlogfile', passlog, out]
    return [
        Job(first_pass, f'{label} (pass 1/2)', duration, passlog),
        Job(second_pass, f'{label} (pass 2/2)', duration, passlog),
    ]


def build_jobs(
    plan: EditPlan,
    output_path: Path,
    video_duration: float | None = None,
    media: list | None = None,
    size_scale: float = 1.0,
    label: str = 'Encoding',
) -> list[Job]:
    args = build_ffmpeg_args(plan, output_path, video_duration=video_duration, media=media, size_scale=size_scale)
    duration = output_duration(plan, video_duration, media)
    encoder = _value_after(args, '-c:v')
    target = size_target_mb(plan, video_duration, media)
    if target is not None and '-b:v' in args and encoder in _TWO_PASS_ENCODERS and '-filter_complex' not in args:
        return _two_pass(args, duration, label)
    temp_file = _value_after(args, '-i') if _value_after(args, '-f') == 'concat' else None
    return [Job(args, label, duration, temp_file=temp_file)]
