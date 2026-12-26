"""How requests are understood: plain English in, the right plan out."""
from __future__ import annotations
from pathlib import Path

import pytest

from models import ClarificationError, EditPlan
from normalize import normalize
from parser import parse
from spelling import correct_spelling, suggest_commands

_F = [Path('clip.mp4')]
_DUR = 120.0


def plan(text: str, files=None, url=None) -> EditPlan:
    r = parse(text, files=files or (None if url else _F), video_duration=_DUR, url=url)
    assert isinstance(r, EditPlan), f'{text!r} -> {r!r}'
    return r


def ask(text: str, files=None) -> ClarificationError:
    r = parse(text, files=files or _F, video_duration=_DUR)
    assert isinstance(r, ClarificationError), f'{text!r} -> {r!r}'
    return r


# ---------------------------------------------------------------------------
# Requests the old parser got backwards.  Each of these used to run and be wrong.
# ---------------------------------------------------------------------------

class TestNoLongerBackwards:
    def test_remove_audio_is_not_extract(self):
        p = plan('remove the audio')
        assert p.mute and not p.extract_audio

    def test_normalize_is_not_extract(self):
        p = plan('normalize the audio')
        assert p.normalize_audio and not p.extract_audio

    def test_speed_multiplier_is_not_a_resize(self):
        p = plan('speed it up 2x')
        assert p.speed == 2.0 and p.target_scale_pct is None

    def test_double_speed_is_not_a_resize(self):
        p = plan('double the speed')
        assert p.speed == 2.0 and p.target_scale_pct is None

    def test_aac_stays_aac(self):
        assert plan('rip the audio as aac').audio_format == 'aac'

    def test_crop_with_spaced_dimensions_is_a_crop(self):
        p = plan('crop to 1920 x 1080')
        assert (p.crop_w, p.crop_h) == (1920, 1080) and p.target_resolution is None

    def test_exact_dimensions_are_not_rounded_to_a_preset(self):
        p = plan('scale to 1920 x 1080')
        assert (p.target_width, p.target_height) == (1920, 1080) and p.target_resolution is None

    def test_convert_from_format_is_not_a_trim(self):
        p = plan('convert from avi to mp4')
        assert p.target_format == 'mp4' and p.trim_start is None and p.trim_end is None

    def test_convert_uses_the_destination_format(self):
        assert plan('change it from mp4 to mkv').target_format == 'mkv'
        assert plan('change it from mkv to webm').target_format == 'webm'

    def test_from_resolution_to_resolution(self):
        p = plan('from 1080 to 720')
        assert p.target_resolution == '720p' and p.trim_start is None

    def test_to_the_end(self):
        p = plan('from 1:00 to the end')
        assert p.trim_start == 60.0 and p.trim_end is None

    def test_trim_seconds_are_not_a_resolution(self):
        p = plan('keep the first 480 seconds')
        assert p.trim_end == 480.0 and p.target_resolution is None

    def test_max_minutes_is_not_a_filesize(self):
        p = plan('keep the first 5 minutes')
        assert p.target_filesize_mb is None

    def test_get_rid_of_first_removes_them(self):
        p = plan('get rid of the first 10 seconds')
        assert p.trim_start == 10.0

    def test_trim_the_first_removes_them(self):
        assert plan('trim the first 5 seconds').trim_start == 5.0

    def test_keep_the_first_keeps_them(self):
        p = plan('keep the first 5 seconds')
        assert (p.trim_start, p.trim_end) == (0.0, 5.0)

    def test_remove_a_range_removes_it(self):
        p = plan('remove 0:10 to 0:20')
        assert p.delete_ranges == [(10.0, 20.0)] and p.trim_start is None

    def test_aspect_ratio_with_slang_digit(self):
        assert plan('crop to 4:3').crop_aspect == '4:3'
        assert plan('crop to 2:1').crop_aspect == '2:1'

    def test_bare_format_is_a_convert(self):
        p = plan('mp4')
        assert p.target_format == 'mp4' and not p.extract_audio

    def test_half_a_minute_is_not_half_size(self):
        p = plan('keep the first half minute')
        assert p.trim_end == 30.0 and p.target_scale_pct is None

    def test_sync_is_not_extract(self):
        p = plan('sync the audio by 200ms')
        assert p.audio_delay == pytest.approx(0.2) and not p.extract_audio


# ---------------------------------------------------------------------------
# Trim phrasing
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text,start,end', [
    ('can you please cut this from 1:30 to 2:45 for me', 90, 165),
    ('i want to trim it down to 30 seconds', 0, 30),
    ('just give me the first minute', 0, 60),
    ('only keep the last 30 secs', 90, 120),
    ('keep everything after 1:00', 60, 120),
    ('from 1:00 onwards', 60, None),
    ('start at 1:00', 60, None),
    ('start from 90 seconds', 90, None),
    ('stop at 1:30', 0, 90),
    ('everything up to 1:00', 0, 60),
    ('up until 1:30', 0, 90),
    ('10 seconds starting at 0:30', 30, 40),
    ('1m30s to 2m', 90, 120),
    ('from 1 minute 30 seconds to 2 minutes', 90, 120),
    ('from 1 minute and 30 seconds to 2 minutes', 90, 120),
    ('from one minute to two minutes', 60, 120),
    ('first 90 secs', 0, 90),
    ('first one and a half minutes', 0, 90),
    ('the first minute and a half', 0, 90),
    ('at 0:30 for 10 seconds', 30, 40),
    ('chop off the last minute', 0, 60),
    ('trim off the first 5 seconds', 5, 120),
    ('from the start to 0:30', 0, 30),
    ('the last hour', 0, 120),
    ('1h20m to 1h30m', 4800, 5400),
])
def test_trim_phrasing(text, start, end):
    p = plan(text)
    assert p.trim_start == pytest.approx(start), text
    if end is None:
        assert p.trim_end is None, text
    else:
        assert p.trim_end == pytest.approx(end), text


def test_range_the_wrong_way_round_is_questioned():
    r = ask('cut from 2:00 to 1:00')
    assert r.code == 'trim_range_invalid'
    assert r.options


@pytest.mark.parametrize('text,ranges', [
    ('cut out 0:10-0:20', [(10, 20)]),
    ('delete the part from 1:00 to 1:30', [(60, 90)]),
    ('cut out 0:10-0:20 and 0:40-0:50', [(10, 20), (40, 50)]),
    ('remove between 1:00 and 1:30', [(60, 90)]),
])
def test_delete_ranges(text, ranges):
    assert plan(text).delete_ranges == ranges


# ---------------------------------------------------------------------------
# Multi-part requests
# ---------------------------------------------------------------------------

def test_commas_split_clauses():
    p = plan('cut from 1:30 to 2:45, make it 720p, compress for discord')
    assert p.trim_start == 90.0 and p.target_resolution == '720p' and p.target_preset == 'discord'


def test_then_chain():
    p = plan('trim to 30 seconds then make it 720p then convert to webm')
    assert p.trim_end == 30.0 and p.target_resolution == '720p' and p.target_format == 'webm'


def test_ops_combine():
    p = plan('speed it up 2x, make it black and white, remove the audio and rotate left')
    assert p.speed == 2.0 and p.grayscale and p.mute and p.rotate == 270


def test_and_inside_black_and_white_does_not_split():
    p = plan('make it black and white and 720p')
    assert p.grayscale and p.target_resolution == '720p'


def test_conflict_is_explained_in_english():
    r = ask('make it 720p and make it 1080p')
    assert r.code == 'conflicting_intent'
    assert 'resolutions' in r.reason and 'target_resolution' not in r.reason


def test_unknown_clause_is_flagged_not_dropped_silently():
    p = plan('convert to mp4 and add some sparkles')
    assert p.target_format == 'mp4'
    assert any('sparkles' in w for w in p.warnings)


# ---------------------------------------------------------------------------
# Operations, by the words people use
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text,expected', [
    ('make it go faster', 1.5),
    ('double the speed', 2.0),
    ('speed up by 50%', 1.5),
    ('speed up to 150%', 1.5),
    ('speed up to 1.5x', 1.5),
    ('1.5x speed', 1.5),
    ('twice as fast', 2.0),
    ('slow it down by half', 0.5),
    ('slow it down to 0.25x', 0.25),
    ('slow down by 25%', 0.75),
    ('slowmo', 0.5),
    ('slow mo', 0.5),
    ('slow motion', 0.5),
    ('super slow mo', 0.25),
    ('quarter speed', 0.25),
    ('half speed', 0.5),
    ('timelapse it', 10.0),
    ('3 times faster', 3.0),
    ('three times faster', 3.0),
    ('2x slower', 0.5),
    ('play it at 150% speed', 1.5),
])
def test_speed_phrasing(text, expected):
    p = plan(text)
    assert p.speed == pytest.approx(expected), text
    assert p.target_scale_pct is None, text


@pytest.mark.parametrize('text,expected', [
    ('turn it 90 degrees clockwise', 90),
    ('rotate it 90 degrees to the left', 270),
    ('rotate counterclockwise', 270),
    ('rotate by 180', 180),
    ('rotate it right', 90),
    ('turn it upside down', 180),
    ('rotate ninety degrees', 90),
    ('rotate 90', 90),
    ('90 degrees', 90),
    ('rotate', 90),
])
def test_rotate_phrasing(text, expected):
    assert plan(text).rotate == expected, text


def test_turn_into_is_not_a_rotate():
    p = plan('turn it into a webm')
    assert p.rotate is None and p.target_format == 'webm'


def test_odd_angle_is_refused():
    assert ask('rotate 45 degrees').code == 'rotate_angle_unsupported'


@pytest.mark.parametrize('text', [
    'get rid of the sound', 'no audio please', 'without sound', 'turn off the sound',
    'take out the audio', 'mute it', 'mute', 'silent', 'kill the audio',
])
def test_mute_phrasing(text):
    p = plan(text)
    assert p.mute, text
    assert not p.extract_audio, text


@pytest.mark.parametrize('text', [
    'just the audio', 'audio only', 'give me the audio', 'extract the audio', 'save the sound as a wav',
    'pull out the music as flac', 'rip the audio', 'strip audio',
])
def test_extract_phrasing(text):
    p = plan(text)
    assert p.extract_audio, text
    assert not p.mute, text


@pytest.mark.parametrize('text,factor,db', [
    ('turn it up', 1.5, None),
    ('make it louder', 1.5, None),
    ('turn the volume down', 0.5, None),
    ('quieter', 0.5, None),
    ('increase the volume by 20%', 1.2, None),
    ('set volume to 150%', 1.5, None),
    ('lower the volume by 25%', 0.75, None),
    ('double the volume', 2.0, None),
    ('reduce volume by 6db', None, -6.0),
    ('boost by 3db', None, 3.0),
    ('minus 3db', None, -3.0),
    ('+6db', None, 6.0),
])
def test_volume_phrasing(text, factor, db):
    p = plan(text)
    assert p.volume == (pytest.approx(factor) if factor else None), text
    assert p.volume_db == (pytest.approx(db) if db else None), text


@pytest.mark.parametrize('text,field,value', [
    ('black & white', 'grayscale', True),
    ('b&w', 'grayscale', True),
    ('greyscale', 'grayscale', True),
    ('make it grey', 'grayscale', True),
    ('sepia', 'sepia', True),
    ('vintage look', 'sepia', True),
    ('invert the colours', 'invert', True),
    ('make it brighter', 'brightness', 0.1),
    ('turn up the brightness', 'brightness', 0.1),
    ('make it darker', 'brightness', -0.1),
    ('more contrast', 'contrast', 1.25),
    ('less contrast', 'contrast', 0.8),
    ('more vibrant', 'saturation', 1.4),
    ('make the colours pop', 'saturation', 1.4),
    ('less saturated', 'saturation', 0.6),
    ('sharpen it', 'sharpen', True),
    ('blur it', 'blur', True),
    ('stabilize it', 'stabilize', True),
    ('stabilise it', 'stabilize', True),
    ('fix the shake', 'stabilize', True),
    ('deinterlace', 'deinterlace', True),
    ('denoise it', 'denoise', 'both'),
    ('remove background noise', 'denoise', 'audio'),
    ('clean up the audio', 'denoise', 'audio'),
    ('remove the silence', 'trim_silence', True),
    ('fade in', 'fade_in', 1.0),
    ('fade in for 3 seconds', 'fade_in', 3.0),
    ('3 second fade in', 'fade_in', 3.0),
    ('fade out', 'fade_out', 1.0),
    ('fade to black', 'fade_out', 1.0),
    ('set fps to 60', 'fps', 60.0),
    ('60 fps', 'fps', 60.0),
    ('framerate of 24', 'fps', 24.0),
    ('make it mono', 'audio_channels', 1),
    ('convert to stereo', 'audio_channels', 2),
    ('48khz', 'audio_sample_rate', 48000),
    ('reverse it', 'reverse', True),
    ('play it backwards', 'reverse', True),
    ('loop 5 times', 'loop_count', 5),
    ('repeat 3x', 'loop_count', 3),
    ('loop it', 'loop_count', 2),
    ('loop for 1 minute', 'loop_duration', 60.0),
    ('split into 5 parts', 'split_parts', 5),
    ('split in half', 'split_parts', 2),
    ('split every minute', 'split_seconds', 60.0),
    ('cut into 30 second clips', 'split_seconds', 30.0),
    ('strip the metadata', 'strip_metadata', True),
    ('what is the resolution', 'show_info', True),
    ("what's the duration", 'show_info', True),
    ('how long is this', 'show_info', True),
    ('info', 'show_info', True),
    ('gif', 'make_gif', True),
    ('turn this into a gif', 'make_gif', True),
    ('screenshot', 'screenshot', True),
    ('give me a thumbnail', 'screenshot', True),
    ('take a picture at 0:10', 'screenshot_at', 10.0),
    ('thumbnail at 30 seconds', 'screenshot_at', 30.0),
    ('one frame every 5 seconds', 'frames_every', 5.0),
    ('every frame', 'frames_every', 0.0),
    ('h265', 'video_codec', 'h265'),
    ('using hevc', 'video_codec', 'h265'),
    ('x264', 'video_codec', 'h264'),
    ('av1', 'video_codec', 'av1'),
    ('use my gpu', 'hw_accel', 'auto'),
    ('with nvenc', 'hw_accel', 'nvidia'),
    ('using nvidia gpu', 'hw_accel', 'nvidia'),
    ('on my radeon', 'hw_accel', 'amd'),
    ('with quicksync', 'hw_accel', 'intel'),
    ('high quality', 'quality', 'high'),
    ('low quality', 'quality', 'low'),
    ('crf 20', 'crf', 20),
    ('without re-encoding', 'stream_copy', True),
    ('no re-encoding', 'stream_copy', True),
    ('copy the streams', 'stream_copy', True),
    ('remux to mkv', 'stream_copy', True),
    ('at 5 mbps', 'video_bitrate_kbps', 5000),
    ('bitrate 2000k', 'video_bitrate_kbps', 2000),
    ('320 kbps', 'audio_bitrate_kbps', 320),
])
def test_operation_phrasing(text, field, value):
    p = plan(text)
    got = getattr(p, field)
    if isinstance(value, float):
        assert got == pytest.approx(value), text
    else:
        assert got == value, text


@pytest.mark.parametrize('text,field,value', [
    ('1280x720', 'target_width', 1280),
    ('1280 by 720', 'target_height', 720),
    ('width 1280', 'target_width', 1280),
    ('1280 wide', 'target_width', 1280),
    ('720 tall', 'target_height', 720),
    ('height 720', 'target_height', 720),
    ('half the resolution', 'target_scale_pct', 50.0),
    ('double the size', 'target_scale_pct', 200.0),
    ('make it 50%', 'target_scale_pct', 50.0),
    ('crop to 16:9', 'crop_aspect', '16:9'),
    ('crop it square', 'crop_aspect', '1:1'),
    ('make it vertical', 'crop_aspect', '9:16'),
    ('remove black bars', 'auto_crop', True),
    ('letterbox to 16:9', 'pad_aspect', '16:9'),
    ('pad to 4:3', 'pad_aspect', '4:3'),
    ('add black bars to make it square', 'pad_aspect', '1:1'),
])
def test_frame_phrasing(text, field, value):
    assert getattr(plan(text), field) == value, text


def test_crop_position():
    p = plan('crop to 640x480 top right')
    assert p.crop_anchor == 'top right'


def test_crop_edges():
    assert plan('crop the top 100 pixels').crop_edges == {'top': 100}
    assert plan('crop 50 pixels from the left').crop_edges == {'left': 50}
    assert plan('crop 10 pixels off the sides').crop_edges == {'left': 10, 'right': 10}


def test_bars_without_a_shape_asks_which():
    r = ask('add black bars')
    assert r.code == 'pad_needs_aspect'
    assert any('16:9' in o for o in r.options)


@pytest.mark.parametrize('text,mb', [
    ('compress under 50 mb', 50),
    ('get it under 8 megs', 8),
    ('fit in 10mb', 10),
    ('shrink to 1 gig', 1024),
    ('25mb', 25),
    ('around 25 mb', 25),
    ('2 gb max', 2048),
    ('smaller than 25 mb', 25),
    ('no bigger than 25 mb', 25),
    ('compress this to 25mb', 25),
    ('twenty five megabytes', 25),
])
def test_size_phrasing(text, mb):
    assert plan(text).target_filesize_mb == pytest.approx(mb), text


@pytest.mark.parametrize('text,preset', [
    ('for whatsapp', 'whatsapp'), ('send on discord', 'discord'), ('post to twitter', 'twitter'),
    ('instagram', 'instagram'), ('for my phone', 'mobile'), ('for ig', 'instagram'), ('for tiktok', 'tiktok'),
    ('for reddit', 'reddit'), ('for yt', 'youtube'), ('for x', 'twitter'), ('nitro', 'discord_nitro'),
])
def test_preset_phrasing(text, preset):
    assert plan(text).target_preset == preset, text


@pytest.mark.parametrize('text,level,pct', [
    ('compress it a lot', 'max', None),
    ('compress slightly', 'light', None),
    ('make it as small as possible', 'max', None),
    ('reduce the file size by 30%', None, 70.0),
    ('50% smaller', None, 50.0),
    ('make it 50% smaller', None, 50.0),
    ('half the file size', None, 50.0),
])
def test_compress_strength(text, level, pct):
    p = plan(text)
    assert p.compress, text
    assert p.compress_level == level, text
    assert p.target_size_pct == pct, text


@pytest.mark.parametrize('text', ['smaller file size', 'make the file smaller', 'reduce file size'])
def test_size_words_that_mean_file_size(text):
    p = plan(text)
    assert p.compress, text


def test_lower_resolution_is_a_resize():
    assert plan('lower resolution').target_scale_pct == 50.0


def test_smaller_alone_still_asks():
    r = ask('make it smaller')
    assert r.options == ['smaller resolution', 'smaller filesize']
    assert r.source == 'smaller'


def test_compress_and_smaller_needs_no_question():
    assert plan('compress it to make it smaller').compress


# ---------------------------------------------------------------------------
# Honest refusals
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text,code', [
    ('remove watermark', 'removal_unsupported'),
    ('remove the background', 'removal_unsupported'),
    ('color grade it', 'color_grade_unsupported'),
    ('convert to hdr', 'hdr_unsupported'),
    ('green screen it', 'chroma_key_unsupported'),
    ('ai upscale it', 'upscale_unsupported'),
    ('transcribe it', 'transcribe_unsupported'),
    ('blur the faces', 'selective_blur_unsupported'),
    ('h265 webm', 'codec_container_mismatch'),
    ('add subtitles', 'no_subtitle_file'),
    ('add watermark', 'no_watermark_file'),
    ('replace the audio', 'no_audio_file'),
])
def test_refusals_say_why(text, code):
    assert ask(text).code == code


def test_plain_upscale_still_works():
    assert plan('upscale to 1080p').target_resolution == '1080p'


def test_remove_background_noise_is_not_a_refusal():
    assert plan('remove background noise').denoise == 'audio'


def test_merge_needs_two_files():
    r = ask('merge these')
    assert r.code == 'merge_needs_files'


def test_speed_out_of_range():
    assert ask('speed it up 500x').code == 'speed_out_of_range'


def test_trim_and_loop_together():
    assert ask('keep the first 5 seconds and loop it 3 times').code == 'loop_trim_unsupported'


# ---------------------------------------------------------------------------
# Side files
# ---------------------------------------------------------------------------

def test_subtitle_file_found_by_extension():
    files = [Path('subs.srt'), Path('clip.mp4')]
    p = plan('burn subtitles', files=files)
    assert p.subtitle_mode == 'burn'
    assert p.subtitle_file == Path('subs.srt')
    assert p.inputs == [Path('clip.mp4')]


def test_embed_is_not_burn():
    p = plan('embed subtitles', files=[Path('subs.srt'), Path('clip.mp4')])
    assert p.subtitle_mode == 'embed'


def test_subtitle_file_alone_means_burn():
    p = plan('add', files=[Path('subs.srt'), Path('clip.mp4')])
    assert p.subtitle_mode == 'burn'


def test_sibling_subtitle_file_is_found(tmp_path):
    video = tmp_path / 'movie.mp4'
    (tmp_path / 'movie.srt').touch()
    p = plan('burn subtitles', files=[video])
    assert p.subtitle_file == tmp_path / 'movie.srt'


def test_image_with_video_is_a_watermark():
    p = plan('add watermark bottom left', files=[Path('logo.png'), Path('clip.mp4')])
    assert p.watermark_file == Path('logo.png')
    assert p.overlay_pos == 'bottom left'
    assert p.inputs == [Path('clip.mp4')]


def test_audio_with_video_replace_and_mix():
    files = [Path('song.mp3'), Path('clip.mp4')]
    assert plan('replace the audio', files=files).audio_mode == 'replace'
    p = plan('add background music', files=files)
    assert p.audio_mode == 'mix'
    assert p.audio_file == Path('song.mp3')
    assert p.inputs == [Path('clip.mp4')]


def test_image_and_audio_make_a_video():
    p = plan('make a video', files=[Path('cover.jpg'), Path('song.mp3')])
    assert p.still_image
    assert p.inputs == [Path('cover.jpg'), Path('song.mp3')]


def test_text_overlay_keeps_case_and_spelling():
    p = plan('add text Helo Wrold at the top')
    assert p.overlay_text == 'Helo Wrold'
    assert p.overlay_pos == 'top'


def test_text_overlay_then_more_edits():
    p = plan('add text "Big News" and make it 720p')
    assert p.overlay_text == 'Big News'
    assert p.target_resolution == '720p'


# ---------------------------------------------------------------------------
# Downloads keep their own vocabulary
# ---------------------------------------------------------------------------

class TestDownloadWords:
    URL = 'https://example.com/v'

    def test_best_quality_stays_a_download_option(self):
        p = plan('download the best quality', url=self.URL)
        assert p.download_quality == 'best' and p.quality is None

    def test_thumbnail_stays_a_download_option(self):
        p = plan('download with thumbnail', url=self.URL)
        assert p.download_thumbnail and not p.screenshot

    def test_metadata_stays_a_download_option(self):
        p = plan('download with metadata', url=self.URL)
        assert p.download_metadata and not p.show_info

    def test_subs_stay_a_download_option(self):
        p = plan('get it with english subs', url=self.URL)
        assert p.download_subs and p.subtitle_mode is None

    def test_source_site_is_not_a_preset(self):
        assert plan('download from twitter', url=self.URL).target_preset is None

    def test_edits_after_download(self):
        p = plan('download and speed it up 2x', url=self.URL)
        assert p.download_url == self.URL and p.speed == 2.0


# ---------------------------------------------------------------------------
# Spelling
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('typed,fixed', [
    ('compres', 'compress'), ('comprss', 'compress'), ('conver', 'convert'), ('convrt', 'convert'),
    ('revese', 'reverse'), ('rotaet', 'rotate'), ('viedo', 'video'), ('downlaod', 'download'),
    ('mergge', 'merge'), ('subtitels', 'subtitles'), ('watermrk', 'watermark'), ('instgram', 'instagram'),
    ('resolutoin', 'resolution'), ('grayscle', 'grayscale'), ('discrod', 'discord'), ('h256', 'h265'),
    ('gfi', 'gif'), ('mvk', 'mkv'), ('loudr', 'louder'), ('screnshot', 'screenshot'), ('youtub', 'youtube'),
    ('degres', 'degrees'), ('normlize', 'normalize'), ('volumn', 'volume'), ('wbem', 'webm'), ('tiktk', 'tiktok'),
])
def test_typos_get_fixed(typed, fixed):
    result = correct_spelling(typed)
    assert result.text == fixed, typed
    assert result.corrections == [(typed, fixed)]


@pytest.mark.parametrize('text', [
    'the quick brown fox jumps over the lazy dog',
    'my cat ate the video',
    'starting at 0:30 ending at 1:00',
    'quarter speed',
    'first half',
    'trip house mouse',
    'this is a picture of my clip',
    'make it look nice and sharp please',
])
def test_real_words_are_left_alone(text):
    result = correct_spelling(text)
    assert result.text == text
    assert result.corrections == []


@pytest.mark.parametrize('text', [
    'cut C:/videos/clp.mp4', 'from 1:30 to 2:45', 'https://youtu.be/abcde', 'add1 x2y3',
])
def test_paths_times_and_urls_are_left_alone(text):
    assert correct_spelling(text).corrections == []


def test_tie_is_a_question_not_a_guess():
    r = ask('convert to mp5')
    assert r.code == 'did_you_mean'
    assert r.options == ['mp3', 'mp4']
    assert r.source == 'mp5'


def test_typo_in_full_request_works():
    p = plan('comprss for discrod and revese it')
    assert p.target_preset == 'discord' and p.reverse
    assert ('discrod', 'discord') in p.corrections


def test_autocorrect_can_be_turned_off():
    r = parse('revese it', files=_F, autocorrect=False)
    assert not (isinstance(r, EditPlan) and r.reverse)


def test_suggestions_are_relevant():
    # Requests that really do fail to parse, sharing a word or two with an example.
    assert any('contrast' in s for s in suggest_commands('contrast'))
    assert any('watermark' in s for s in suggest_commands('wobbly watermark'))
    assert any('frame' in s for s in suggest_commands('frame the shot'))


def test_gibberish_gets_no_suggestions():
    assert suggest_commands('qqqq zzzz') == []


# ---------------------------------------------------------------------------
# Normalizing
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('raw,expected', [
    ('1m30s', '90 seconds'),
    ('2 minutes and 30 seconds', '150 seconds'),
    ('1h 5m', '3900 seconds'),
    ('half an hour', '30 minutes'),
    ('a minute and a half', '90 seconds'),
    ('2 and a half minutes', '2.5 minutes'),
    ('three parts', '3 parts'),
    ('twenty five seconds', '25 seconds'),
    ('crop to 4:3', 'crop to 4:3'),
    ('crop to 2:1', 'crop to 2:1'),
    ('1920 x 1080', '1920 x 1080'),
    ('colour', 'color'),
])
def test_normalize_rewrites(raw, expected):
    assert normalize(raw) == expected


def test_commas_between_digits_stay():
    assert ' and ' not in normalize('1,000')


def test_punctuation_is_dropped():
    assert normalize('convert to mp4!') == 'convert to mp4'
    assert normalize('make it 1.5x.') == 'make it 1.5x'
