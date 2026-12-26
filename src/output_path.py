from __future__ import annotations
from pathlib import Path
from models import EditPlan
from builder import PRESET_OUTPUT
from timeparse import fmt_time


def _op_suffix(plan: EditPlan) -> str:
    """Suffix for edits with no bigger name to go by; first one wins."""
    if plan.speed:
        return '_faster' if plan.speed > 1 else '_slower'
    named = (
        (plan.reverse, '_reversed'), (plan.rotate, '_rotated'), (plan.flip_h or plan.flip_v, '_flipped'),
        (plan.mute, '_muted'), (plan.volume is not None or plan.volume_db is not None, '_volume'),
        (plan.normalize_audio, '_normalized'), (plan.trim_silence, '_nosilence'),
        (plan.denoise, '_denoised'), (plan.audio_mode == 'replace', '_newaudio'), (plan.audio_mode == 'mix', '_music'),
        (plan.audio_delay is not None, '_synced'), (plan.subtitle_mode == 'burn', '_subbed'),
        (plan.subtitle_mode == 'embed', '_subbed'), (plan.subtitle_mode == 'remove', '_nosubs'),
        (plan.watermark, '_watermarked'), (plan.overlay_text, '_text'), (plan.grayscale, '_gray'),
        (plan.sepia, '_sepia'), (plan.invert, '_inverted'),
        (plan.brightness is not None or plan.contrast is not None or plan.saturation is not None, '_adjusted'),
        (plan.blur, '_blurred'), (plan.sharpen, '_sharpened'), (plan.stabilize, '_stabilized'),
        (plan.deinterlace, '_deinterlaced'), (plan.fade_in or plan.fade_out, '_fade'), (plan.fps, f'_{plan.fps or 0:g}fps'),
        (plan.loop_count or plan.loop_duration, '_looped'), (plan.delete_ranges, '_edited'),
        (plan.pad_aspect, '_padded'), (plan.auto_crop, '_cropped'), (plan.crop_edges, '_cropped'),
        (plan.strip_metadata, '_clean'), (plan.video_codec, f'_{plan.video_codec}'),
    )
    for condition, suffix in named:
        if condition:
            return suffix
    return ''


def derive_output_path(plan: EditPlan, input_path: Path) -> Path:
    """Derive an output path from an EditPlan when -o is not specified.

    Priority for suffix: trim > resize > compress.
    Extension: target_format if a conversion is requested, else original ext.
    Never returns a path equal to input_path — appends _out if needed.
    """
    stem = input_path.stem
    original_ext = input_path.suffix  # includes dot, e.g. '.mp4'

    is_merge = len(plan.inputs) > 1 and not plan.still_image

    if plan.still_image:
        # Named after the song, not the cover art.
        audio = plan.inputs[1]
        out = audio.parent / f"{audio.stem}.{plan.target_format or 'mp4'}"

    elif plan.screenshot:
        fmt = plan.image_format or 'png'
        if plan.screenshot_at is None:
            where = 'frame'
        elif plan.screenshot_at < 0:
            where = 'lastframe'
        else:
            where = 'frame_' + fmt_time(plan.screenshot_at).replace(':', 'm').replace('.', '_')
        out = input_path.parent / f"{stem}_{where}.{fmt}"

    elif plan.frames_every is not None:
        fmt = plan.image_format or 'png'
        out = input_path.parent / f"{stem}_frames" / f"{stem}_%05d.{fmt}"

    elif plan.subtitle_mode == 'extract':
        out = input_path.parent / f"{stem}.{plan.subtitle_format or 'srt'}"

    elif plan.make_gif:
        out = input_path.parent / f"{stem}.gif"

    elif plan.split_seconds or plan.split_parts:
        ext = f".{plan.target_format}" if plan.target_format else original_ext
        out = input_path.parent / f"{stem}_part%03d{ext}"

    elif plan.extract_audio:
        fmt = plan.audio_format or 'mp3'
        out = input_path.parent / f"{stem}.{fmt}"

    elif is_merge:
        fmt = plan.target_format or original_ext.lstrip('.')
        out = input_path.parent / f"merged.{fmt}"

    else:
        is_trim = plan.trim_start is not None or plan.trim_end is not None
        is_resize = bool(
            plan.target_resolution or plan.target_width or
            plan.target_height or plan.target_scale_pct is not None
        )
        is_crop = bool(plan.crop_w or plan.crop_h or plan.crop_aspect)
        is_compress = (
            plan.target_filesize_mb is not None or bool(plan.target_preset)
            or plan.target_size_pct is not None or plan.compress
        )

        if is_trim:
            suffix = '_trimmed'
        elif is_crop:
            suffix = '_cropped'
        elif is_resize:
            if plan.target_resolution:
                suffix = f'_{plan.target_resolution}'
            elif plan.target_width and plan.target_height:
                suffix = f'_{plan.target_width}x{plan.target_height}'
            elif plan.target_scale_pct is not None:
                suffix = f'_{int(plan.target_scale_pct)}pct'
            else:
                suffix = '_resized'
        elif is_compress:
            suffix = '_compressed'
        else:
            suffix = _op_suffix(plan)

        if plan.target_preset and plan.target_preset in PRESET_OUTPUT:
            out_ext = f".{PRESET_OUTPUT[plan.target_preset][0]}"
        elif plan.target_format:
            out_ext = f".{plan.target_format}"
        elif plan.image_format and input_path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff'):
            out_ext = f".{plan.image_format}"
        elif plan.video_codec == 'prores':
            out_ext = '.mov'
        elif plan.video_codec in ('vp9', 'av1') and original_ext.lower() in ('.avi', '.flv', '.wmv'):
            out_ext = '.mkv'
        else:
            out_ext = original_ext
        out = input_path.parent / f"{stem}{suffix}{out_ext}"

    if out == input_path:
        out = input_path.parent / f"{stem}_out{original_ext}"

    return out


def unique_path(path: Path) -> Path:
    """path, or the first free name_2.ext, name_3.ext… so nothing gets overwritten."""
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1
