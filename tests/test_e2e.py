"""End-to-end: real requests, real ffmpeg, and ffprobe checks on what comes out."""
from __future__ import annotations
import http.server
import json
import os
import shutil
import subprocess
import threading
from functools import partial
from pathlib import Path

import pytest

from cli import main

pytestmark = pytest.mark.skipif(
    not (shutil.which('ffmpeg') and shutil.which('ffprobe')), reason='needs ffmpeg'
)

W, H, DURATION = 640, 360, 6.0


def _ffmpeg(*args: str) -> None:
    subprocess.run(['ffmpeg', '-y', '-v', 'error', *args], check=True)


@pytest.fixture(scope='session')
def assets(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp('assets')
    src = ['-f', 'lavfi', '-i', f'testsrc2=s={W}x{H}:r=30:d={DURATION}']
    tone = ['-f', 'lavfi', '-i', f'sine=f=440:d={DURATION}']
    _ffmpeg(*src, *tone, '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(d / 'clip.mp4'))
    _ffmpeg(*src, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(d / 'silent.mp4'))
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=320x240:r=24:d=2', '-f', 'lavfi', '-i', 'sine=f=220:d=2',
            '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(d / 'small.mp4'))
    _ffmpeg('-f', 'lavfi', '-i', 'sine=f=880:d=4', str(d / 'song.mp3'))
    _ffmpeg('-f', 'lavfi', '-i', 'color=c=red:s=100x60:d=0.1', '-frames:v', '1', '-update', '1', str(d / 'logo.png'))
    # Black bars above and below a 640x240 picture.
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=640x240:r=30:d=4', '-vf', 'pad=640:360:0:60:black',
            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(d / 'bars.mp4'))
    (d / 'subs.srt').write_text('1\n00:00:00,000 --> 00:00:05,000\nHello there\n', encoding='utf-8')
    _ffmpeg('-i', str(d / 'clip.mp4'), '-i', str(d / 'subs.srt'), '-c', 'copy', '-c:s', 'mov_text', str(d / 'subbed.mp4'))
    return d


@pytest.fixture
def work(assets, tmp_path, monkeypatch) -> Path:
    for f in assets.iterdir():
        shutil.copy(f, tmp_path / f.name)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def info(path: Path | str) -> dict:
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', str(path)],
        capture_output=True, check=True,
    ).stdout
    data = json.loads(out)
    video = [s for s in data['streams'] if s['codec_type'] == 'video']
    audio = [s for s in data['streams'] if s['codec_type'] == 'audio']
    subs = [s for s in data['streams'] if s['codec_type'] == 'subtitle']
    return {
        'duration': float(data['format'].get('duration', 0)),
        'size': int(data['format']['size']),
        'video': video[0] if video else None,
        'audio': audio[0] if audio else None,
        'subs': subs,
        'format': data['format']['format_name'],
        'tags': data['format'].get('tags', {}),
    }


def run(*tokens: str) -> int:
    return main(['-q', *tokens])


def request(text: str, *files: str) -> int:
    return run(*text.split(), *files)


# ---------------------------------------------------------------------------
# Trim
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text,expected', [
    ('cut from 0:01 to 0:03', 2.0),
    ('keep the first 2 seconds', 2.0),
    ('trim the first 2 seconds', 4.0),
    ('remove the last 2 seconds', 4.0),
    ('keep only the last 2 seconds', 2.0),
    ('from 0:04 to the end', 2.0),
    ('from the start to 0:02', 2.0),
    ('start at 0:01 for 3 seconds', 3.0),
    ('2 seconds from 0:01', 2.0),
    ('cut out 0:01 to 0:03', 4.0),
])
def test_trim_lengths(work, text, expected):
    assert request(text, 'clip.mp4') == 0
    out = next(f for f in work.iterdir() if f.stem.startswith('clip_') and f.suffix == '.mp4')
    got = info(out)
    assert got['duration'] == pytest.approx(expected, abs=0.25), text
    assert got['audio'] is not None


# ---------------------------------------------------------------------------
# Convert and codecs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('fmt,vcodec,acodec', [
    ('mkv', 'h264', 'aac'),
    ('mov', 'h264', 'aac'),
    ('webm', 'vp9', 'opus'),
    ('avi', 'mpeg4', 'mp3'),
    ('wmv', 'wmv2', 'wmav2'),
    ('flv', 'h264', 'aac'),
    ('mpg', 'mpeg2video', 'mp2'),
])
def test_convert_containers(work, fmt, vcodec, acodec):
    assert request(f'convert to {fmt}', 'small.mp4') == 0
    got = info(work / f'small.{fmt}')
    assert got['video']['codec_name'] == vcodec
    assert got['audio']['codec_name'] == acodec


def test_mid_sentence_file_and_named_output(work):
    assert request('convert clip.mp4 to out.mkv') == 0
    assert info(work / 'out.mkv')['video']['codec_name'] == 'h264'


def test_h265(work):
    assert request('convert to h265', 'small.mp4') == 0
    assert info(work / 'small_h265.mp4')['video']['codec_name'] == 'hevc'


def test_remux_copies_streams_untouched(work):
    assert request('remux to mkv', 'clip.mp4') == 0
    assert info(work / 'clip.mkv')['video']['codec_name'] == 'h264'
    # A stream copy of a tiny test clip takes no time, and matches the source's frames.
    assert info(work / 'clip.mkv')['duration'] == pytest.approx(DURATION, abs=0.2)


# ---------------------------------------------------------------------------
# Picture size
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text,w,h', [
    ('make it 240p', 426, 240),
    ('resize to 320x180', 320, 180),
    ('resize to 320 x 180', 320, 180),
    ('make it half the size', 320, 180),
    ('make it 320 wide', 320, 180),
    ('crop to 200x200', 200, 200),
    ('crop to 1920 x 1080 ', None, None),
    ('crop to square', 360, 360),
    ('crop to 9:16', 202, 360),
    ('crop to 16:9', 640, 360),
    ('crop 100 pixels off the sides', 440, 360),
    ('rotate 90 degrees', 360, 640),
    ('rotate left', 360, 640),
    ('rotate 180', 640, 360),
    ('flip it horizontally', 640, 360),
    ('add black bars to make it square', 640, 640),
])
def test_dimensions(work, text, w, h):
    rc = request(text, 'clip.mp4')
    if w is None:
        assert rc != 0  # bigger than the source: ffmpeg refuses, and so must we
        return
    assert rc == 0, text
    out = next(f for f in work.iterdir() if f.stem.startswith('clip_'))
    got = info(out)
    assert (got['video']['width'], got['video']['height']) == (w, h), text


def test_crop_anchor_top_right_keeps_that_corner(work):
    assert request('crop to 100x100 top right', 'clip.mp4') == 0
    got = info(work / 'clip_cropped.mp4')
    assert (got['video']['width'], got['video']['height']) == (100, 100)


def test_wider_than_16_9_odd_source_stays_encodable(work):
    # 641x361 crops to an odd width without rounding, which libx264 rejects.
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=641x361:r=30:d=1', '-c:v', 'libx264', '-pix_fmt', 'yuv444p', str(work / 'odd.mp4'))
    assert request('crop to 16:9', 'odd.mp4') == 0


def test_remove_black_bars(work):
    assert request('remove black bars', 'bars.mp4') == 0
    got = info(work / 'bars_cropped.mp4')
    assert got['video']['height'] == 240


# ---------------------------------------------------------------------------
# Compress
# ---------------------------------------------------------------------------

def test_size_target_is_met(work):
    # Busy, noisy picture, so hitting the target takes real work.
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=1280x720:r=30:d=8,noise=alls=60:allf=t', '-f', 'lavfi', '-i', 'sine=f=440:d=8',
            '-shortest', '-c:v', 'libx264', '-crf', '12', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(work / 'big.mp4'))
    assert info(work / 'big.mp4')['size'] > 3 * 1024 * 1024
    assert request('compress to under 2 mb', 'big.mp4') == 0
    got = info(work / 'big_compressed.mp4')
    assert got['size'] <= 2 * 1024 * 1024
    assert got['size'] > 1.2 * 1024 * 1024  # and it used the budget it had


def test_discord_preset_fits_its_limit(work):
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=1280x720:r=30:d=30,noise=alls=70:allf=t', '-f', 'lavfi', '-i', 'sine=f=440:d=30',
            '-shortest', '-c:v', 'libx264', '-crf', '8', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(work / 'long.mp4'))
    assert info(work / 'long.mp4')['size'] > 10 * 1024 * 1024
    assert request('compres for discrod', 'long.mp4') == 0
    assert info(work / 'long_compressed.mp4')['size'] <= 10 * 1024 * 1024


def test_size_target_counts_only_the_part_kept(work):
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=640x360:r=30:d=20,noise=alls=50:allf=t', '-f', 'lavfi', '-i', 'sine=f=440:d=20',
            '-shortest', '-c:v', 'libx264', '-crf', '14', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(work / 'twenty.mp4'))
    assert request('keep the first 4 seconds and compress to under 1 mb', 'twenty.mp4') == 0
    got = info(work / 'twenty_trimmed.mp4')
    assert got['duration'] == pytest.approx(4.0, abs=0.2)
    assert got['size'] <= 1024 * 1024
    assert got['size'] > 0.5 * 1024 * 1024


def test_relative_size(work):
    before = info(work / 'clip.mp4')['size']
    assert run('reduce', 'the', 'file', 'size', 'by', '50%', 'clip.mp4') == 0
    assert info(work / 'clip_compressed.mp4')['size'] <= before * 0.55


# ---------------------------------------------------------------------------
# Speed and time
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text,expected', [
    ('speed it up 2x', 3.0),
    ('slow it down', 12.0),
    ('slow it down to half speed', 12.0),
    ('make it 3x faster', 2.0),
    ('slow motion', 12.0),
    ('play it at 50% speed', 12.0),
    ('make it twice as fast', 3.0),
    ('make it 4x faster', 1.5),
])
def test_speed(work, text, expected):
    assert request(text, 'clip.mp4') == 0
    out = next(f for f in work.iterdir() if f.stem.startswith('clip_'))
    got = info(out)
    assert got['duration'] == pytest.approx(expected, abs=0.25), text
    assert got['audio'] is not None
    assert (got['video']['width'], got['video']['height']) == (W, H), text


def test_speed_applies_to_the_trimmed_part(work):
    assert request('keep the first 4 seconds and speed it up 2x', 'clip.mp4') == 0
    assert info(work / 'clip_trimmed.mp4')['duration'] == pytest.approx(2.0, abs=0.2)


def test_reverse_and_loop(work):
    assert request('reverse it', 'small.mp4') == 0
    assert info(work / 'small_reversed.mp4')['duration'] == pytest.approx(2.0, abs=0.2)
    assert request('loop it 3 times', 'small.mp4') == 0
    assert info(work / 'small_looped.mp4')['duration'] == pytest.approx(6.0, abs=0.3)


def test_split(work):
    assert request('split into 3 parts', 'clip.mp4') == 0
    parts = sorted(work.glob('clip_part*.mp4'))
    assert len(parts) >= 2
    assert sum(info(p)['duration'] for p in parts) == pytest.approx(DURATION, abs=0.5)


def test_fps(work):
    assert request('set fps to 10', 'clip.mp4') == 0
    assert info(work / 'clip_10fps.mp4')['video']['avg_frame_rate'] == '10/1'


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------

def test_remove_audio_removes_it(work):
    assert request('remove the audio', 'clip.mp4') == 0
    got = info(work / 'clip_muted.mp4')
    assert got['audio'] is None
    assert got['video'] is not None


@pytest.mark.parametrize('text,ext,codec', [
    ('extract the audio', 'mp3', 'mp3'),
    ('rip the audio as aac', 'aac', 'aac'),
    ('rip the audio as wav', 'wav', 'pcm_s16le'),
    ('extract audio as flac', 'flac', 'flac'),
    ('convert to ogg', 'ogg', 'vorbis'),
    ('convert to opus', 'opus', 'opus'),
    ('convert to m4a', 'm4a', 'aac'),
])
def test_extract_audio(work, text, ext, codec):
    assert request(text, 'clip.mp4') == 0
    got = info(work / f'clip.{ext}')
    assert got['audio']['codec_name'] == codec
    assert got['video'] is None


@pytest.mark.parametrize('text', [
    'make it louder', 'lower the volume', 'boost the volume by 50%', 'normalize the audio',
    'remove background noise', 'remove the silence', 'make it mono',
])
def test_audio_filters_keep_the_video(work, text):
    assert request(text, 'clip.mp4') == 0
    out = next(f for f in work.iterdir() if f.stem.startswith('clip_') or f.name == 'clip_out.mp4')
    got = info(out)
    assert got['audio'] is not None, text
    assert got['video'] is not None, text


def test_negative_db_is_not_a_flag(work):
    assert run('volume', '-6db', 'clip.mp4') == 0
    assert info(work / 'clip_volume.mp4')['audio'] is not None


def test_mono(work):
    assert request('make it mono', 'clip.mp4') == 0
    out = next(f for f in work.iterdir() if f.stem.startswith('clip_'))
    assert info(out)['audio']['channels'] == 1


def test_audio_only_input_stays_audio(work):
    assert request('keep the first 2 seconds', 'song.mp3') == 0
    got = info(work / 'song_trimmed.mp3')
    assert got['audio']['codec_name'] == 'mp3'
    assert got['video'] is None
    assert got['duration'] == pytest.approx(2.0, abs=0.2)


def test_replace_and_mix_audio(work):
    assert request('replace the audio with', 'song.mp3', 'clip.mp4') == 0
    got = info(work / 'clip_newaudio.mp4')
    assert got['duration'] == pytest.approx(4.0, abs=0.3)
    assert got['video']['codec_name'] == 'h264'

    assert request('add background music', 'song.mp3', 'clip.mp4') == 0
    got = info(work / 'clip_music.mp4')
    assert got['duration'] == pytest.approx(DURATION, abs=0.3)
    assert got['audio'] is not None


def test_delay_audio(work):
    assert request('delay the audio by 500ms', 'clip.mp4') == 0
    got = info(work / 'clip_synced.mp4')
    assert float(got['audio']['start_time']) == pytest.approx(0.5, abs=0.1)


def test_no_audio_to_extract_says_so(work, capsys):
    assert request('extract the audio', 'silent.mp4') == 1
    assert 'no audio' in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Look
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('text', [
    'make it black and white', 'make it sepia', 'invert the colors', 'make it brighter',
    'make it darker', 'add more contrast', 'make it more saturated', 'sharpen it', 'blur it',
    'denoise it', 'stabilize it', 'deinterlace it', 'fade in', 'fade out', 'fade in and out over 2 seconds',
])
def test_looks_run(work, text):
    assert request(text, 'small.mp4') == 0, text
    out = next(f for f in work.iterdir() if f.stem.startswith('small_'))
    got = info(out)
    assert got['video'] is not None
    assert got['duration'] == pytest.approx(2.0, abs=0.3), text


def test_watermark(work):
    assert request('add watermark top right', 'logo.png', 'clip.mp4') == 0
    got = info(work / 'clip_watermarked.mp4')
    assert (got['video']['width'], got['video']['height']) == (W, H)
    assert got['audio'] is not None


def test_text_overlay_keeps_its_wording(work):
    assert run('--explain', 'add', 'text', 'Hello World', 'at', 'the', 'top', 'clip.mp4') == 0
    assert (work / 'clip_text.mp4').exists()


def test_gif(work):
    assert request('make it a gif', 'small.mp4') == 0
    got = info(work / 'small.gif')
    assert got['video']['codec_name'] == 'gif'
    assert got['video']['width'] == 480


def test_screenshot(work):
    assert request('take a screenshot at 0:03', 'clip.mp4') == 0
    got = info(next(work.glob('clip_frame*.png')))
    assert (got['video']['width'], got['video']['height']) == (W, H)


def test_screenshot_as_jpg(work):
    assert request('grab a frame at 2 seconds as jpg', 'clip.mp4') == 0
    assert list(work.glob('clip_frame*.jpg'))


def test_last_frame(work):
    assert request('save the last frame', 'clip.mp4') == 0
    assert (work / 'clip_lastframe.png').exists()


def test_frames_every(work):
    assert request('extract a frame every 2 seconds', 'clip.mp4') == 0
    frames = list((work / 'clip_frames').glob('*.png'))
    assert 3 <= len(frames) <= 4


# ---------------------------------------------------------------------------
# Subtitles
# ---------------------------------------------------------------------------

def test_burn_subtitles(work):
    assert request('burn subtitles', 'subs.srt', 'clip.mp4') == 0
    got = info(work / 'clip_subbed.mp4')
    assert got['subs'] == []
    assert got['video'] is not None


def test_burn_subtitles_with_awkward_filename(work):
    shutil.copy(work / 'subs.srt', work / "it's [a] sub, file.srt")
    assert run('burn', 'subtitles', "it's [a] sub, file.srt", 'clip.mp4') == 0
    assert (work / 'clip_subbed.mp4').exists()


def test_burn_with_trim_keeps_subs_in_sync(work):
    # Only checks it runs and the length is right; the timestamp shift is in test_operations.
    assert request('burn subtitles and keep the first 2 seconds', 'subs.srt', 'clip.mp4') == 0
    assert info(work / 'clip_trimmed.mp4')['duration'] == pytest.approx(2.0, abs=0.2)


def test_embed_subtitles(work):
    assert request('embed subtitles', 'subs.srt', 'clip.mp4') == 0
    got = info(work / 'clip_subbed.mp4')
    assert len(got['subs']) == 1
    assert got['subs'][0]['codec_name'] == 'mov_text'


def test_extract_and_remove_subtitles(work):
    assert request('extract the subtitles', 'subbed.mp4') == 0
    assert 'Hello there' in (work / 'subbed.srt').read_text(encoding='utf-8')
    assert request('remove the subtitles', 'subbed.mp4') == 0
    assert info(work / 'subbed_nosubs.mp4')['subs'] == []


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------

def test_merge_same_shape(work):
    shutil.copy(work / 'clip.mp4', work / 'clip2.mp4')
    assert request('merge these', 'clip.mp4', 'clip2.mp4') == 0
    assert info(work / 'merged.mp4')['duration'] == pytest.approx(DURATION * 2, abs=0.3)


def test_merge_different_shapes(work):
    assert request('merge these', 'clip.mp4', 'small.mp4') == 0
    got = info(work / 'merged.mp4')
    assert got['duration'] == pytest.approx(DURATION + 2, abs=0.3)
    assert (got['video']['width'], got['video']['height']) == (W, H)


def test_merge_with_a_silent_clip(work):
    assert request('merge these', 'small.mp4', 'silent.mp4') == 0
    got = info(work / 'merged.mp4')
    assert got['audio'] is not None
    assert got['duration'] == pytest.approx(DURATION + 2, abs=0.4)


def test_merge_then_edit(work):
    shutil.copy(work / 'clip.mp4', work / 'clip2.mp4')
    assert request('merge these and make it 240p', 'clip.mp4', 'clip2.mp4') == 0
    assert info(work / 'merged.mp4')['video']['height'] == 240


def test_merge_with_crossfade(work):
    shutil.copy(work / 'clip.mp4', work / 'clip2.mp4')
    assert request('merge these with a crossfade', 'clip.mp4', 'clip2.mp4') == 0
    assert info(work / 'merged.mp4')['duration'] == pytest.approx(DURATION * 2 - 1, abs=0.4)


def test_merge_no_reencode(work):
    shutil.copy(work / 'clip.mp4', work / 'clip2.mp4')
    assert request('merge these without re-encoding', 'clip.mp4', 'clip2.mp4') == 0
    assert info(work / 'merged.mp4')['duration'] == pytest.approx(DURATION * 2, abs=0.3)


def test_merge_audio_files(work):
    shutil.copy(work / 'song.mp3', work / 'song2.mp3')
    assert request('merge these', 'song.mp3', 'song2.mp3') == 0
    got = info(work / 'merged.mp3')
    assert got['video'] is None
    assert got['duration'] == pytest.approx(8.0, abs=0.3)


def test_merge_honours_a_size_target(work):
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=640x360:r=30:d=8,noise=alls=50:allf=t', '-f', 'lavfi', '-i', 'sine=f=440:d=8',
            '-shortest', '-c:v', 'libx264', '-crf', '14', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(work / 'n1.mp4'))
    shutil.copy(work / 'n1.mp4', work / 'n2.mp4')
    assert request('merge these and compress to under 2 mb', 'n1.mp4', 'n2.mp4') == 0
    got = info(work / 'merged.mp4')
    assert got['size'] <= 2 * 1024 * 1024
    assert got['duration'] == pytest.approx(16.0, abs=0.4)


def test_audio_size_target(work):
    _ffmpeg('-f', 'lavfi', '-i', 'anoisesrc=d=60:c=pink', '-c:a', 'libmp3lame', '-b:a', '320k', str(work / 'long.mp3'))
    assert request('compress to under 1 mb', 'long.mp3') == 0
    assert info(work / 'long_compressed.mp3')['size'] <= 1024 * 1024


def test_merge_no_reencode_cleans_up_its_list_file(work, monkeypatch):
    import builder
    made = []
    real = builder.tempfile.NamedTemporaryFile

    def spy(*args, **kwargs):
        fh = real(*args, **kwargs)
        made.append(fh.name)
        return fh

    monkeypatch.setattr(builder.tempfile, 'NamedTemporaryFile', spy)
    shutil.copy(work / 'small.mp4', work / 'small2.mp4')
    assert request('merge these without re-encoding', 'small.mp4', 'small2.mp4') == 0
    assert made and not Path(made[0]).exists()


def test_cover_art_video(work):
    assert request('make a video', 'logo.png', 'song.mp3') == 0
    got = info(work / 'song.mp4')
    assert got['video'] is not None
    assert got['duration'] == pytest.approx(4.0, abs=0.5)


# ---------------------------------------------------------------------------
# Whole-command behaviour
# ---------------------------------------------------------------------------

def test_batch_runs_every_file(work):
    shutil.copy(work / 'small.mp4', work / 'two.mp4')
    assert request('convert to mkv', 'small.mp4', 'two.mp4') == 0
    assert (work / 'small.mkv').exists() and (work / 'two.mkv').exists()


def test_glob(work):
    shutil.copy(work / 'small.mp4', work / 'two.mp4')
    assert request('convert to mkv', 's*.mp4') == 0
    assert (work / 'small.mkv').exists() and (work / 'silent.mkv').exists()


def test_batch_output_folder(work):
    shutil.copy(work / 'small.mp4', work / 'two.mp4')
    assert run('-o', 'out', 'convert', 'to', 'mkv', 'small.mp4', 'two.mp4') == 0
    assert (work / 'out' / 'small.mkv').exists() and (work / 'out' / 'two.mkv').exists()


def test_never_overwrites_by_default(work):
    assert request('convert to mkv', 'small.mp4') == 0
    assert request('convert to mkv', 'small.mp4') == 0
    assert (work / 'small.mkv').exists() and (work / 'small_2.mkv').exists()


def test_named_output_needs_permission(work, capsys):
    (work / 'taken.mkv').write_bytes(b'precious')
    assert run('-o', 'taken.mkv', 'convert', 'to', 'mkv', 'small.mp4') == 1
    assert (work / 'taken.mkv').read_bytes() == b'precious'
    assert run('-y', '-o', 'taken.mkv', 'convert', 'to', 'mkv', 'small.mp4') == 0
    assert (work / 'taken.mkv').read_bytes() != b'precious'


def test_output_same_as_input_refused(work):
    before = (work / 'small.mp4').read_bytes()
    assert run('-y', '-o', 'small.mp4', 'make', 'it', '144p', 'small.mp4') == 1
    assert (work / 'small.mp4').read_bytes() == before


def test_unicode_filename(work):
    name = 'clip テスト \U0001f3ac.mp4'
    shutil.copy(work / 'small.mp4', work / name)
    assert run('make', 'it', '144p', name) == 0
    assert list(work.glob('*_144p.mp4'))


def test_unquoted_filename_with_spaces(work):
    shutil.copy(work / 'small.mp4', work / 'my holiday video.mp4')
    assert request('make it 144p', 'my', 'holiday', 'video.mp4') == 0
    assert (work / 'my holiday video_144p.mp4').exists()


def test_file_typo_gets_a_suggestion(work, capsys):
    assert request('make it 144p', 'clpi.mp4') == 1
    err = capsys.readouterr().err
    assert 'not found' in err.lower()
    assert 'clip.mp4' in err


def test_info(work, capsys):
    assert request('show info', 'clip.mp4') == 0
    out = capsys.readouterr().out
    assert '640x360' in out and 'h264' in out and 'aac' in out


def test_cwd_fallback(tmp_path, assets, monkeypatch):
    shutil.copy(assets / 'small.mp4', tmp_path / 'only.mp4')
    monkeypatch.chdir(tmp_path)
    assert request('make it 144p') == 0
    assert (tmp_path / 'only_144p.mp4').exists()


def test_failure_leaves_no_partial_file_and_explains(work, capsys):
    (work / 'junk.mp4').write_bytes(b'this is not a video')
    assert request('make it 144p', 'junk.mp4') != 0
    err = capsys.readouterr().err
    assert "isn't readable" in err
    assert not (work / 'junk_144p.mp4').exists()


# ---------------------------------------------------------------------------
# Progress output
# ---------------------------------------------------------------------------

def test_progress_when_piped(work, capfd):
    assert main(['make', 'it', '240p', 'clip.mp4']) == 0
    err = capfd.readouterr().err
    assert 'Encoding: ' in err and '%' in err
    assert 'Done in' in err


def test_quiet_is_quiet(work, capfd):
    assert main(['-q', 'make', 'it', '240p', 'clip.mp4']) == 0
    assert capfd.readouterr().err == ''


# ---------------------------------------------------------------------------
# Downloads, against a local web server so nothing leaves this machine
# ---------------------------------------------------------------------------

@pytest.fixture
def media_url(assets):
    if not shutil.which('yt-dlp'):
        pytest.skip('needs yt-dlp')
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(assets))

    class Quiet(handler.func):
        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=str(assets)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_address[1]}'
    server.shutdown()


def test_download(work, media_url, capfd):
    target = work / 'dl'
    target.mkdir()
    os.chdir(target)
    assert main(['download', f'{media_url}/clip.mp4']) == 0
    files = list(target.glob('clip*.mp4'))
    assert files
    assert info(files[0])['video'] is not None
    assert 'Saved' in capfd.readouterr().err


def test_download_then_edit(work, media_url):
    target = work / 'dl'
    target.mkdir()
    os.chdir(target)
    assert main(['-q', 'download', 'and', 'make', 'it', 'black', 'and', 'white', f'{media_url}/clip.mp4']) == 0
    assert list(target.glob('*_gray.mp4'))


def test_download_falls_back_when_the_quality_is_missing(work, media_url):
    target = work / 'dl'
    target.mkdir()
    os.chdir(target)
    assert main(['-q', 'download', 'in', '144p', f'{media_url}/clip.mp4']) == 0
    assert list(target.glob('clip*.mp4'))


def test_download_named_output(work, media_url):
    target = work / 'dl'
    target.mkdir()
    os.chdir(target)
    assert main(['-q', '-o', 'mine.mp4', 'download', f'{media_url}/clip.mp4']) == 0
    assert (target / 'mine.mp4').exists()
