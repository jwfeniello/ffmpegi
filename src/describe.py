"""Say what a plan will do, in plain English."""
from __future__ import annotations
from models import EditPlan
from timeparse import fmt_time


def _trim_phrase(plan: EditPlan) -> str:
    if plan.trim_start and plan.trim_end is not None:
        return f'keep {fmt_time(plan.trim_start)} to {fmt_time(plan.trim_end)}'
    if plan.trim_end is not None:
        return f'keep the first {fmt_time(plan.trim_end)}'
    return f'start at {fmt_time(plan.trim_start or 0)}'


def describe_plan(plan: EditPlan) -> list[str]:
    """Short phrases, one per thing the plan does."""
    out: list[str] = []

    def add(condition, phrase) -> None:
        if condition:
            out.append(phrase() if callable(phrase) else phrase)

    add(plan.still_image, 'make a video from the image and audio')
    add(len(plan.inputs) > 1 and not plan.still_image, lambda: f'merge {len(plan.inputs)} files')
    add(plan.crossfade, lambda: f'{plan.crossfade:g}s crossfades')
    add(plan.trim_start is not None or plan.trim_end is not None, lambda: _trim_phrase(plan))
    add(plan.delete_ranges, lambda: 'remove ' + ', '.join(f'{fmt_time(a)} to {fmt_time(b)}' for a, b in plan.delete_ranges))
    add(plan.split_parts, lambda: f'split into {plan.split_parts} parts')
    add(plan.split_seconds, lambda: f'split every {fmt_time(plan.split_seconds)}')
    add(plan.speed, lambda: f'{plan.speed:g}x speed')
    add(plan.reverse, 'reverse')
    add(plan.loop_count, lambda: f'play {plan.loop_count} times')
    add(plan.loop_duration, lambda: f'loop for {fmt_time(plan.loop_duration)}')
    add(plan.rotate, lambda: f'rotate {plan.rotate} degrees')
    add(plan.flip_h, 'flip horizontally')
    add(plan.flip_v, 'flip vertically')
    add(plan.auto_crop, 'remove black bars')
    add(plan.crop_w or plan.crop_h, lambda: f'crop to {plan.crop_w or "full"}x{plan.crop_h or "full"}' + (f' ({plan.crop_anchor})' if plan.crop_anchor else ''))
    add(plan.crop_aspect, lambda: f'crop to {plan.crop_aspect}')
    add(plan.crop_edges, lambda: 'crop ' + ', '.join(f'{v}px off the {k}' for k, v in plan.crop_edges.items()))
    add(plan.target_resolution, lambda: f'scale to {plan.target_resolution}')
    add(plan.target_width and plan.target_height, lambda: f'resize to {plan.target_width}x{plan.target_height}')
    add(plan.target_width and not plan.target_height, lambda: f'resize to {plan.target_width} wide')
    add(plan.target_height and not plan.target_width, lambda: f'resize to {plan.target_height} tall')
    add(plan.target_scale_pct, lambda: f'scale to {plan.target_scale_pct:g}%')
    add(plan.pad_aspect, lambda: f'add bars to reach {plan.pad_aspect}')
    add(plan.grayscale, 'black and white')
    add(plan.sepia, 'sepia')
    add(plan.invert, 'invert colours')
    add(plan.brightness is not None, lambda: 'brighter' if plan.brightness > 0 else 'darker')
    add(plan.contrast is not None, lambda: 'more contrast' if plan.contrast > 1 else 'less contrast')
    add(plan.saturation is not None, lambda: 'more saturated' if plan.saturation > 1 else 'less saturated')
    add(plan.sharpen, 'sharpen')
    add(plan.blur, 'blur')
    add(plan.stabilize, 'stabilize')
    add(plan.deinterlace, 'deinterlace')
    add(plan.denoise, lambda: {'audio': 'remove audio noise', 'video': 'remove video noise'}.get(plan.denoise, 'remove noise'))
    add(plan.fade_in, lambda: f'{plan.fade_in:g}s fade in')
    add(plan.fade_out, lambda: f'{plan.fade_out:g}s fade out')
    add(plan.fps, lambda: f'{plan.fps:g} fps')
    add(plan.subtitle_mode == 'burn', 'burn in subtitles')
    add(plan.subtitle_mode == 'embed', 'embed subtitles')
    add(plan.subtitle_mode == 'extract', 'extract subtitles')
    add(plan.subtitle_mode == 'remove', 'remove subtitles')
    add(plan.watermark, lambda: f'add watermark ({plan.overlay_pos or "bottom right"})')
    add(plan.overlay_text, lambda: f'add text "{plan.overlay_text}"')
    add(plan.make_gif, 'make a GIF')
    add(plan.screenshot, lambda: 'grab a frame' + (f' at {fmt_time(plan.screenshot_at)}' if plan.screenshot_at and plan.screenshot_at > 0 else ''))
    add(plan.frames_every is not None, lambda: f'save a frame every {fmt_time(plan.frames_every)}' if plan.frames_every else 'save every frame')
    add(plan.extract_audio, lambda: f'extract audio as {plan.audio_format or "mp3"}')
    add(plan.mute, 'remove audio')
    add(plan.volume is not None, lambda: f'volume x{plan.volume:g}')
    add(plan.volume_db is not None, lambda: f'volume {plan.volume_db:+g} dB')
    add(plan.normalize_audio, 'normalize audio')
    add(plan.trim_silence, 'remove silence')
    add(plan.audio_delay is not None, lambda: f'shift audio {plan.audio_delay:+g}s')
    add(plan.audio_channels == 1, 'mono')
    add(plan.audio_channels == 2, 'stereo')
    add(plan.audio_mode == 'replace', 'replace the audio')
    add(plan.audio_mode == 'mix', 'add background audio')
    bare_compress = plan.compress and plan.target_preset == 'youtube'
    add(plan.target_preset and not plan.target_filesize_mb and not bare_compress, lambda: f'fit {plan.target_preset.replace("_", " ")}')
    add(plan.target_filesize_mb, lambda: f'fit under {plan.target_filesize_mb:g} MB')
    add(plan.target_size_pct, lambda: f'{plan.target_size_pct:g}% of the file size')
    add(plan.compress and (bare_compress or not plan.target_preset) and not plan.target_filesize_mb and not plan.target_size_pct,
        lambda: {'max': 'compress hard', 'light': 'compress lightly'}.get(plan.compress_level or '', 'compress'))
    add(plan.target_format, lambda: f'convert to {plan.target_format}')
    add(plan.video_codec, lambda: f'{plan.video_codec} video')
    add(plan.hw_accel, lambda: f'{plan.hw_accel} GPU' if plan.hw_accel != 'auto' else 'GPU')
    add(plan.quality, lambda: f'{plan.quality} quality')
    add(plan.crf is not None, lambda: f'CRF {plan.crf}')
    add(plan.video_bitrate_kbps, lambda: f'{plan.video_bitrate_kbps} kbps video')
    add(plan.audio_bitrate_kbps, lambda: f'{plan.audio_bitrate_kbps} kbps audio')
    add(plan.audio_sample_rate, lambda: f'{plan.audio_sample_rate / 1000:g} kHz')
    add(plan.show_info, 'show info')
    add(plan.stream_copy, 'no re-encode')
    add(plan.strip_metadata, 'strip metadata')
    add(plan.download_url, lambda: f'download {plan.download_url}')
    add(plan.record_screen, 'record the screen')
    return out
