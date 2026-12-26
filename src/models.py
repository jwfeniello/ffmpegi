from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class EditPlan:
    inputs: list[Path] = field(default_factory=list)
    trim_start: float | None = None
    trim_end: float | None = None
    target_resolution: str | None = None
    target_format: str | None = None
    target_filesize_mb: float | None = None
    target_preset: str | None = None
    extract_audio: bool = False
    audio_format: str | None = None
    # yt-dlp download fields
    download_url: str | None = None
    download_quality: str | None = None       # "1080p","720p","best","worst"
    download_format: str | None = None        # video container: "mp4","mkv","webm"
    download_audio_only: bool = False         # -x flag
    download_audio_format: str | None = None  # "mp3","wav","m4a","flac","aac","opus"
    download_subs: bool = False
    download_sub_lang: str | None = None      # "en","es",… default "en"
    download_sub_auto: bool = False           # auto-generated subs
    download_playlist: bool | None = None     # None=default, True=force, False=single
    download_thumbnail: bool = False
    download_metadata: bool = False
    # Arbitrary resize (beyond preset resolutions)
    target_width: int | None = None
    target_height: int | None = None
    target_scale_pct: float | None = None
    stretch: bool = False                     # WxH may distort instead of fit-and-pad
    # Crop
    crop_w: int | None = None
    crop_h: int | None = None
    crop_x: int | None = None      # left offset in px; None = auto-center
    crop_y: int | None = None      # top offset in px; None = auto-center
    crop_aspect: str | None = None  # "16:9", "4:3", "1:1", etc.
    crop_anchor: str | None = None  # "top right", "left", … None = centre
    crop_edges: dict | None = None  # {"top": 100} — pixels to remove per edge
    auto_crop: bool = False         # detect and remove black bars
    pad_aspect: str | None = None   # add bars to reach an aspect ratio
    # Screen recording
    record_screen: bool = False
    record_audio_device: str | None = None
    record_duration: float | None = None
    record_audio: bool = False      # asked for audio: use the default device, don't prompt
    # Time
    speed: float | None = None      # 2.0 = twice as fast
    reverse: bool = False
    loop_count: int | None = None   # total plays
    loop_duration: float | None = None
    delete_ranges: list = field(default_factory=list)  # [(start, end), …] removed from the middle
    split_parts: int | None = None
    split_seconds: float | None = None
    # Picture
    rotate: int | None = None       # 90, 180, 270 clockwise
    flip_h: bool = False
    flip_v: bool = False
    grayscale: bool = False
    sepia: bool = False
    invert: bool = False
    brightness: float | None = None
    contrast: float | None = None
    saturation: float | None = None
    blur: bool = False
    sharpen: bool = False
    denoise: str | None = None      # "video", "audio", "both"
    stabilize: bool = False
    deinterlace: bool = False
    fade_in: float | None = None
    fade_out: float | None = None
    crossfade: float | None = None  # merge transition length in seconds
    fps: float | None = None
    # Encoding
    video_codec: str | None = None  # "h264", "h265", "vp9", "av1", "prores"
    quality: str | None = None      # "high", "low"
    crf: int | None = None
    encoder_speed: str | None = None  # "fast", "slow"
    hw_accel: str | None = None     # "nvidia", "amd", "intel", "apple", "auto"
    stream_copy: bool = False       # no re-encode
    video_bitrate_kbps: int | None = None
    compress: bool = False          # re-encode for size even with no explicit target
    compress_level: str | None = None  # "light", "max"
    target_size_pct: float | None = None  # output size as % of the input size
    # Audio
    mute: bool = False
    volume: float | None = None     # linear factor
    volume_db: float | None = None
    normalize_audio: bool = False
    trim_silence: bool = False
    audio_delay: float | None = None  # seconds; negative = audio earlier
    audio_channels: int | None = None
    audio_bitrate_kbps: int | None = None
    audio_sample_rate: int | None = None
    audio_file: Path | None = None
    audio_mode: str | None = None   # "replace", "mix"
    # Overlays and subtitles
    subtitle_mode: str | None = None  # "burn", "embed", "extract", "remove"
    subtitle_file: Path | None = None
    subtitle_format: str | None = None
    watermark: bool = False
    watermark_file: Path | None = None
    overlay_pos: str | None = None
    overlay_text: str | None = None
    # Stills
    make_gif: bool = False
    screenshot: bool = False
    screenshot_at: float | None = None
    frames_every: float | None = None  # 0 = every frame
    image_format: str | None = None
    still_image: bool = False       # image + audio → video
    # Metadata
    show_info: bool = False
    strip_metadata: bool = False
    # Feedback for the user
    corrections: list = field(default_factory=list)  # [(typed, understood_as), …]
    warnings: list = field(default_factory=list)


@dataclass
class ClarificationError:
    reason: str
    code: str | None = None
    options: list[str] | None = None
    source: str | None = None       # the phrase an option replaces when one is chosen
