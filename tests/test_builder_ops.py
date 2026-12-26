"""The FFmpeg arguments behind each operation."""
from __future__ import annotations
from pathlib import Path

import pytest

from builder import (
    build_ffmpeg_args, build_jobs, build_ytdlp_args, filter_escape, output_duration, size_target_mb, _atempo_chain,
)
from models import EditPlan
from output_path import derive_output_path, unique_path
from probe import MediaInfo

IN = Path('in.mp4')
OUT = Path('out.mp4')


def _plan(**kwargs) -> EditPlan:
    return EditPlan(inputs=[IN], **kwargs)


def _media(**kwargs) -> MediaInfo:
    defaults = dict(
        path=IN, duration=60.0, width=1920, height=1080, fps=30.0, has_video=True, has_audio=True,
        video_codec='h264', audio_codec='aac', bitrate_kbps=8000, size_bytes=60_000_000,
    )
    defaults.update(kwargs)
    return MediaInfo(**defaults)


def _value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _vf(plan: EditPlan, **kwargs) -> str:
    return _value(build_ffmpeg_args(plan, OUT, **kwargs), '-vf')


def _af(plan: EditPlan, **kwargs) -> str:
    return _value(build_ffmpeg_args(plan, OUT, **kwargs), '-af')


class TestSpeed:
    def test_video_and_audio_change_together(self):
        args = build_ffmpeg_args(_plan(speed=2.0), OUT)
        assert 'setpts=PTS/2' in _value(args, '-vf')
        assert 'atempo=2' in _value(args, '-af')

    @pytest.mark.parametrize('speed,count', [(1.5, 1), (2.0, 1), (4.0, 2), (0.5, 1), (0.25, 2), (10.0, 4)])
    def test_atempo_chain_multiplies_out(self, speed, count):
        chain = _atempo_chain(speed)
        assert len(chain) == count
        product = 1.0
        for part in chain:
            product *= float(part.split('=')[1])
        assert product == pytest.approx(speed, rel=0.01)

    def test_trim_length_is_set_on_the_input(self):
        args = build_ffmpeg_args(_plan(speed=2.0, trim_start=10.0, trim_end=20.0), OUT)
        assert args.index('-t') < args.index('-i')
        assert _value(args, '-t') == '10'
        assert '-to' not in args

    def test_plain_trim_keeps_output_to(self):
        assert '-to' in build_ffmpeg_args(_plan(trim_start=10.0, trim_end=20.0), OUT)

    def test_trim_end_alone(self):
        args = build_ffmpeg_args(_plan(trim_end=20.0), OUT)
        assert _value(args, '-to') == '20.0'


class TestFilterOrder:
    def test_rotate_before_crop_before_scale(self):
        vf = _vf(_plan(rotate=90, crop_w=640, crop_h=480, target_resolution='360p'))
        assert vf.index('transpose') < vf.index('crop=') < vf.index('scale=')

    def test_fade_out_comes_after_speed(self):
        vf = _vf(_plan(speed=2.0, fade_out=1.0), video_duration=60.0)
        assert vf.index('setpts') < vf.index('fade=')
        assert 'st=29:' in vf  # 30s long after the speed-up, fade starts 1s before the end

    def test_fade_out_counts_only_the_kept_part(self):
        vf = _vf(_plan(trim_start=10.0, trim_end=20.0, fade_out=2.0), video_duration=60.0)
        assert 'st=8:' in vf

    def test_rotations(self):
        assert _vf(_plan(rotate=90)) == 'transpose=1'
        assert _vf(_plan(rotate=270)) == 'transpose=2'
        assert _vf(_plan(rotate=180)) == 'transpose=1,transpose=1'


class TestSizes:
    def test_scale_keeps_even_dimensions(self):
        vf = _vf(_plan(target_scale_pct=33.3))
        assert 'trunc(iw*0.3330/2)*2' in vf

    def test_odd_exact_dimensions_are_rounded(self):
        vf = _vf(_plan(target_width=641, target_height=361))
        assert 'scale=640:360' in vf

    def test_exact_dimensions_do_not_distort(self):
        vf = _vf(_plan(target_width=640, target_height=640))
        assert 'force_original_aspect_ratio=decrease' in vf and 'pad=640:640' in vf

    def test_stretch_does(self):
        assert _vf(_plan(target_width=640, target_height=640, stretch=True)) == 'scale=640:640'

    def test_width_only(self):
        assert _vf(_plan(target_width=1280)) == 'scale=1280:-2'

    def test_crop_aspect_rounds_to_even(self):
        vf = _vf(_plan(crop_aspect='9:16'))
        assert vf.count('trunc(') == 2

    @pytest.mark.parametrize('anchor,x,y', [
        ('top right', 'iw-ow', '0'), ('bottom left', '0', 'ih-oh'), ('top left', '0', '0'),
        ('bottom right', 'iw-ow', 'ih-oh'), ('center', '(iw-ow)/2', '(ih-oh)/2'), (None, '(iw-ow)/2', '(ih-oh)/2'),
    ])
    def test_crop_anchors(self, anchor, x, y):
        assert _vf(_plan(crop_w=100, crop_h=100, crop_anchor=anchor)) == f'crop=100:100:{x}:{y}'

    def test_crop_edges(self):
        assert _vf(_plan(crop_edges={'top': 10, 'left': 20})) == 'crop=iw-20:ih-10:20:10'

    def test_pad(self):
        assert 'pad=' in _vf(_plan(pad_aspect='16:9'))


class TestAudio:
    def test_mute_drops_the_track(self):
        args = build_ffmpeg_args(_plan(mute=True), OUT)
        assert '-an' in args and '-c:a' not in args

    def test_mute_ignores_audio_filters(self):
        assert '-af' not in build_ffmpeg_args(_plan(mute=True, volume=2.0), OUT)

    def test_loudnorm_sets_a_sane_sample_rate(self):
        args = build_ffmpeg_args(_plan(normalize_audio=True), OUT)
        assert 'loudnorm' in _value(args, '-af')
        assert _value(args, '-ar') == '48000'

    def test_explicit_bitrate(self):
        args = build_ffmpeg_args(_plan(extract_audio=True, audio_format='mp3', audio_bitrate_kbps=320), Path('o.mp3'))
        assert _value(args, '-b:a') == '320k'

    def test_mp3_defaults_to_good_vbr(self):
        args = build_ffmpeg_args(_plan(extract_audio=True, audio_format='mp3'), Path('o.mp3'))
        assert _value(args, '-q:a') == '2'

    def test_high_quality_mp3(self):
        args = build_ffmpeg_args(_plan(extract_audio=True, audio_format='mp3', quality='high'), Path('o.mp3'))
        assert _value(args, '-b:a') == '320k'

    def test_extract_applies_audio_edits(self):
        args = build_ffmpeg_args(_plan(extract_audio=True, audio_format='mp3', normalize_audio=True), Path('o.mp3'))
        assert 'loudnorm' in _value(args, '-af')

    def test_audio_only_input_never_gets_video_flags(self):
        args = build_ffmpeg_args(_plan(trim_end=5.0), Path('o.mp3'), media=[_media(has_video=False)])
        assert '-c:v' not in args and '-vn' in args
        assert _value(args, '-c:a') == 'libmp3lame'

    def test_wmv_gets_a_real_audio_codec(self):
        args = build_ffmpeg_args(_plan(target_format='wmv'), Path('o.wmv'))
        assert _value(args, '-c:a') == 'wmav2'

    def test_delay_maps_a_second_input(self):
        args = build_ffmpeg_args(_plan(audio_delay=0.5), OUT)
        assert _value(args, '-itsoffset') == '0.5'
        assert args.count('-i') == 2
        assert '1:a?' in args
        assert _value(args, '-c:v') == 'copy'

    def test_mix_lowers_the_music(self):
        args = build_ffmpeg_args(
            _plan(audio_mode='mix', audio_file=Path('song.mp3')), OUT, media=[_media()],
        )
        graph = _value(args, '-filter_complex')
        assert 'amix=inputs=2' in graph and 'volume=0.35' in graph

    def test_mix_with_a_silent_video_just_uses_the_music(self):
        args = build_ffmpeg_args(
            _plan(audio_mode='mix', audio_file=Path('song.mp3')), OUT, media=[_media(has_audio=False)],
        )
        assert '-filter_complex' not in args
        assert '1:a' in args

    def test_replace_keeps_the_video_stream_as_is(self):
        args = build_ffmpeg_args(_plan(audio_mode='replace', audio_file=Path('song.mp3')), OUT)
        assert _value(args, '-c:v') == 'copy'
        assert '-shortest' in args


class TestCodecs:
    @pytest.mark.parametrize('codec,hw,encoder', [
        ('h264', None, 'libx264'), ('h265', None, 'libx265'), ('vp9', None, 'libvpx-vp9'), ('av1', None, 'libsvtav1'),
        ('h264', 'nvidia', 'h264_nvenc'), ('h265', 'nvidia', 'hevc_nvenc'), ('h264', 'amd', 'h264_amf'),
        ('h265', 'intel', 'hevc_qsv'), ('h264', 'apple', 'h264_videotoolbox'), ('av1', 'nvidia', 'av1_nvenc'),
    ])
    def test_encoder_choice(self, codec, hw, encoder):
        args = build_ffmpeg_args(_plan(video_codec=codec, hw_accel=hw), OUT)
        assert _value(args, '-c:v') == encoder

    def test_gpu_with_no_codec_named_keeps_the_family(self):
        assert _value(build_ffmpeg_args(_plan(hw_accel='nvidia'), OUT), '-c:v') == 'h264_nvenc'

    def test_gpu_without_that_encoder_falls_back(self):
        plan = _plan(video_codec='prores', hw_accel='nvidia')
        assert _value(build_ffmpeg_args(plan, Path('o.mov')), '-c:v') == 'prores_ks'
        assert plan.warnings

    def test_gpu_auto_alone_is_software(self):
        assert _value(build_ffmpeg_args(_plan(hw_accel='auto'), OUT), '-c:v') == 'libx264'

    @pytest.mark.parametrize('kwargs,flag,value', [
        ({'quality': 'high'}, '-crf', '18'),
        ({'quality': 'low'}, '-crf', '28'),
        ({'compress': True}, '-crf', '28'),
        ({'compress': True, 'compress_level': 'max'}, '-crf', '34'),
        ({'compress': True, 'compress_level': 'light'}, '-crf', '23'),
        ({'crf': 21}, '-crf', '21'),
        ({'quality': 'high', 'hw_accel': 'nvidia'}, '-cq', '19'),
        ({'quality': 'high', 'video_codec': 'h265'}, '-crf', '20'),
        ({'quality': 'high', 'video_codec': 'vp9'}, '-crf', '24'),
        ({'video_bitrate_kbps': 5000}, '-b:v', '5000k'),
        ({'encoder_speed': 'fast'}, '-preset', 'veryfast'),
    ])
    def test_quality_flags(self, kwargs, flag, value):
        assert _value(build_ffmpeg_args(_plan(**kwargs), OUT), flag) == value

    @pytest.mark.parametrize('hw,flag', [
        ('nvidia', '-cq'), ('amd', '-qp_i'), ('intel', '-global_quality'), ('apple', '-q:v'),
    ])
    def test_gpu_encoders_always_get_a_quality_target(self, hw, flag):
        assert flag in build_ffmpeg_args(_plan(hw_accel=hw), OUT)

    def test_software_keeps_its_own_default(self):
        args = build_ffmpeg_args(_plan(), OUT)
        assert '-crf' not in args

    def test_vp9_quality_mode_needs_zero_bitrate(self):
        args = build_ffmpeg_args(_plan(video_codec='vp9', quality='high'), Path('o.webm'))
        assert _value(args, '-b:v') == '0'

    def test_hevc_in_mp4_is_tagged_for_apple(self):
        assert _value(build_ffmpeg_args(_plan(video_codec='h265'), OUT), '-tag:v') == 'hvc1'

    def test_stream_copy(self):
        args = build_ffmpeg_args(_plan(stream_copy=True), OUT)
        assert _value(args, '-c:v') == 'copy' and _value(args, '-c:a') == 'copy'

    def test_mp4_is_web_ready(self):
        assert _value(build_ffmpeg_args(_plan(), OUT), '-movflags') == '+faststart'

    def test_mkv_has_no_faststart(self):
        assert '-movflags' not in build_ffmpeg_args(_plan(), Path('o.mkv'))


class TestSizeTargets:
    def test_budget_uses_the_kept_length(self):
        whole = build_ffmpeg_args(_plan(target_filesize_mb=25.0), OUT, video_duration=100.0, media=[_media(duration=100.0, bitrate_kbps=None)])
        part = build_ffmpeg_args(_plan(target_filesize_mb=25.0, trim_start=0.0, trim_end=10.0), OUT, video_duration=100.0, media=[_media(duration=100.0, bitrate_kbps=None)])
        assert int(_value(part, '-b:v')[:-1]) > int(_value(whole, '-b:v')[:-1]) * 5

    def test_budget_uses_the_length_after_speed(self):
        normal = build_ffmpeg_args(_plan(target_filesize_mb=25.0), OUT, media=[_media(bitrate_kbps=None)])
        fast = build_ffmpeg_args(_plan(target_filesize_mb=25.0, speed=2.0), OUT, media=[_media(bitrate_kbps=None)])
        assert int(_value(fast, '-b:v')[:-1]) > int(_value(normal, '-b:v')[:-1]) * 1.5

    def test_never_spends_more_than_the_source(self):
        args = build_ffmpeg_args(_plan(target_filesize_mb=500.0), OUT, media=[_media(bitrate_kbps=1000)])
        assert int(_value(args, '-b:v')[:-1]) <= 1000

    def test_rate_is_capped(self):
        args = build_ffmpeg_args(_plan(target_filesize_mb=10.0), OUT, media=[_media()])
        assert '-maxrate' in args and '-bufsize' in args

    def test_tight_budget_lowers_the_resolution(self):
        plan = _plan(target_filesize_mb=10.0)
        args = build_ffmpeg_args(plan, OUT, media=[_media(duration=300.0, bitrate_kbps=20000)])
        assert 'scale=-2:' in _value(args, '-vf')
        assert any('Scaling down' in w for w in plan.warnings)

    def test_explicit_resolution_is_respected(self):
        args = build_ffmpeg_args(_plan(target_filesize_mb=10.0, target_resolution='1080p'), OUT, media=[_media(duration=300.0)])
        assert _value(args, '-vf') == 'scale=-2:1080'

    def test_impossible_budget_warns(self):
        plan = _plan(target_filesize_mb=0.1)
        build_ffmpeg_args(plan, OUT, media=[_media(duration=3000.0)])
        assert any('too small' in w for w in plan.warnings)

    def test_audio_shrinks_with_the_budget(self):
        args = build_ffmpeg_args(_plan(target_filesize_mb=1.0), OUT, media=[_media(duration=60.0, bitrate_kbps=None)])
        assert int(_value(args, '-b:a')[:-1]) < 128

    def test_muted_budget_goes_to_video(self):
        loud = build_ffmpeg_args(_plan(target_filesize_mb=10.0), OUT, media=[_media(bitrate_kbps=None)])
        silent = build_ffmpeg_args(_plan(target_filesize_mb=10.0, mute=True), OUT, media=[_media(bitrate_kbps=None)])
        assert int(_value(silent, '-b:v')[:-1]) > int(_value(loud, '-b:v')[:-1])

    def test_preset_limit_applies_when_the_source_is_big(self):
        plan = _plan(target_preset='discord')
        assert size_target_mb(plan, None, [_media(size_bytes=200 * 1024 * 1024)]) == 10.0
        assert '-b:v' in build_ffmpeg_args(plan, OUT, media=[_media(size_bytes=200 * 1024 * 1024)])

    def test_preset_limit_is_ignored_when_far_under_it(self):
        plan = _plan(target_preset='reddit')
        assert size_target_mb(plan, None, [_media(size_bytes=5 * 1024 * 1024)]) is None
        assert '-crf' in build_ffmpeg_args(plan, OUT, media=[_media(size_bytes=5 * 1024 * 1024)])

    def test_preset_limit_counts_only_the_kept_part(self):
        plan = _plan(target_preset='discord', trim_start=0.0, trim_end=1.0)
        assert size_target_mb(plan, None, [_media(duration=60.0, size_bytes=60 * 1024 * 1024)]) is None

    def test_relative_size(self):
        plan = _plan(target_size_pct=50.0, compress=True)
        assert size_target_mb(plan, None, [_media(size_bytes=100 * 1024 * 1024)]) == pytest.approx(50.0)

    def test_preset_never_upscales(self):
        assert 'min(720\\,ih)' in _vf(_plan(target_preset='mobile'))

    def test_two_passes_for_x264_targets(self):
        jobs = build_jobs(_plan(target_filesize_mb=10.0), OUT, media=[_media()])
        assert len(jobs) == 2
        assert jobs[0].args[-1] == '-' and '-an' in jobs[0].args and '-c:a' not in jobs[0].args
        assert jobs[1].args[-1] == 'out.mp4' and '-c:a' in jobs[1].args
        assert _value(jobs[0].args, '-pass') == '1' and _value(jobs[1].args, '-pass') == '2'
        assert jobs[0].duration == 60.0

    def test_one_pass_for_gpu_targets(self):
        assert len(build_jobs(_plan(target_filesize_mb=10.0, hw_accel='nvidia'), OUT, media=[_media()])) == 1

    def test_one_pass_without_a_target(self):
        assert len(build_jobs(_plan(target_resolution='720p'), OUT, media=[_media()])) == 1

    def test_size_scale_tightens(self):
        first = build_ffmpeg_args(_plan(target_filesize_mb=10.0), OUT, media=[_media(bitrate_kbps=None)])
        retry = build_ffmpeg_args(_plan(target_filesize_mb=10.0), OUT, media=[_media(bitrate_kbps=None)], size_scale=0.8)
        assert int(_value(retry, '-b:v')[:-1]) < int(_value(first, '-b:v')[:-1])


class TestOutputDuration:
    @pytest.mark.parametrize('kwargs,expected', [
        ({}, 60.0),
        ({'trim_start': 10.0, 'trim_end': 20.0}, 10.0),
        ({'trim_start': 50.0}, 10.0),
        ({'trim_end': 500.0}, 60.0),
        ({'speed': 2.0}, 30.0),
        ({'speed': 0.5}, 120.0),
        ({'loop_count': 3}, 180.0),
        ({'loop_duration': 90.0}, 90.0),
        ({'delete_ranges': [(10.0, 20.0)]}, 50.0),
        ({'trim_start': 0.0, 'trim_end': 20.0, 'speed': 2.0}, 10.0),
    ])
    def test_lengths(self, kwargs, expected):
        assert output_duration(_plan(**kwargs), 60.0) == pytest.approx(expected)

    def test_unknown_stays_unknown(self):
        assert output_duration(_plan(), None) is None
        assert output_duration(_plan(screenshot=True), 60.0) is None

    def test_merge_adds_up(self):
        plan = EditPlan(inputs=[Path('a.mp4'), Path('b.mp4')])
        assert output_duration(plan, None, [_media(duration=10.0), _media(duration=5.0)]) == 15.0
        plan.crossfade = 1.0
        assert output_duration(plan, None, [_media(duration=10.0), _media(duration=5.0)]) == 14.0


class TestEscaping:
    @pytest.mark.parametrize('raw,escaped', [
        ('plain', 'plain'),
        ("it's", "it\\\\\\'s"),
        ('a:b', 'a\\\\:b'),
        ('[x],y;', '\\[x\\]\\,y\\;'),
    ])
    def test_filter_escape(self, raw, escaped):
        assert filter_escape(raw) == escaped

    def test_windows_path_in_subtitles(self):
        plan = _plan(subtitle_mode='burn', subtitle_file=Path('C:/subs/a.srt'))
        assert 'C\\\\:/subs/a.srt' in _vf(plan)

    def test_trimmed_subtitles_get_their_timestamps_back(self):
        plan = _plan(subtitle_mode='burn', subtitle_file=Path('a.srt'), trim_start=30.0, trim_end=40.0)
        vf = _vf(plan)
        assert vf.index('setpts=PTS+30/TB') < vf.index('subtitles=') < vf.index('setpts=PTS-30/TB')


class TestMerge:
    FILES = [Path('a.mp4'), Path('b.mp4')]

    def _merge(self, media=None, **kwargs):
        return build_ffmpeg_args(EditPlan(inputs=self.FILES, **kwargs), Path('merged.mp4'), media=media)

    def test_matching_clips_skip_scaling(self):
        graph = _value(self._merge([_media(), _media()]), '-filter_complex')
        assert 'scale=' not in graph and 'concat=n=2:v=1:a=1' in graph

    def test_different_sizes_are_fitted_to_the_first(self):
        graph = _value(self._merge([_media(), _media(width=640, height=360)]), '-filter_complex')
        assert 'scale=1920:1080' in graph and 'pad=1920:1080' in graph

    def test_different_rates_are_matched(self):
        graph = _value(self._merge([_media(), _media(fps=24.0)]), '-filter_complex')
        assert 'fps=30' in graph

    def test_silent_clip_gets_a_gap(self):
        graph = _value(self._merge([_media(), _media(has_audio=False, duration=7.0)]), '-filter_complex')
        assert 'anullsrc' in graph and 'atrim=0:7' in graph

    def test_all_silent_means_no_audio(self):
        args = self._merge([_media(has_audio=False), _media(has_audio=False)])
        assert 'a=0' in _value(args, '-filter_complex') and '[a]' not in args

    def test_audio_files_merge_as_audio(self):
        args = build_ffmpeg_args(
            EditPlan(inputs=[Path('a.mp3'), Path('b.mp3')]), Path('m.mp3'),
            media=[_media(has_video=False), _media(has_video=False)],
        )
        assert 'v=0:a=1' in _value(args, '-filter_complex')
        assert '-c:v' not in args

    def test_crossfade(self):
        graph = _value(self._merge([_media(duration=10.0), _media(duration=5.0)], crossfade=1.0), '-filter_complex')
        assert 'xfade=transition=fade:duration=1:offset=9' in graph and 'acrossfade=d=1' in graph

    def test_edits_apply_after_the_merge(self):
        args = self._merge([_media(), _media()], target_resolution='720p')
        graph = _value(args, '-filter_complex')
        assert graph.index('concat=') < graph.index('scale=-2:720')
        assert '[vout]' in args

    def test_stream_copy_uses_the_concat_demuxer(self):
        args = self._merge(stream_copy=True)
        assert _value(args, '-f') == 'concat' and _value(args, '-c') == 'copy'
        listing = Path(_value(args, '-i')).read_text(encoding='utf-8')
        assert listing.count('file ') == 2


class TestStills:
    def test_gif_palette(self):
        args = build_ffmpeg_args(_plan(make_gif=True), Path('o.gif'))
        vf = _value(args, '-vf')
        assert 'palettegen' in vf and 'paletteuse' in vf
        assert '-an' in args and _value(args, '-loop') == '0'

    def test_gif_keeps_a_requested_size(self):
        vf = _value(build_ffmpeg_args(_plan(make_gif=True, target_width=200), Path('o.gif')), '-vf')
        assert 'scale=200:-2' in vf and 'scale=480' not in vf

    def test_screenshot_seeks_before_input(self):
        args = build_ffmpeg_args(_plan(screenshot=True, screenshot_at=90.0), Path('o.png'))
        assert args.index('-ss') < args.index('-i')
        assert _value(args, '-frames:v') == '1'

    def test_last_frame(self):
        args = build_ffmpeg_args(_plan(screenshot=True, screenshot_at=-1.0), Path('o.png'))
        assert _value(args, '-sseof') == '-1'

    def test_frames_every(self):
        assert 'fps=1/5' in _value(build_ffmpeg_args(_plan(frames_every=5.0), Path('o_%05d.png')), '-vf')

    def test_all_frames_has_no_rate_filter(self):
        assert '-vf' not in build_ffmpeg_args(_plan(frames_every=0.0), Path('o_%05d.png'))

    def test_split_parts_use_the_duration(self):
        args = build_ffmpeg_args(_plan(split_parts=3), Path('o_%03d.mp4'), video_duration=60.0)
        assert _value(args, '-segment_time') == '20'
        assert '-force_key_frames' in args

    def test_split_copy_when_asked(self):
        args = build_ffmpeg_args(_plan(split_seconds=10.0, stream_copy=True), Path('o_%03d.mp4'))
        assert _value(args, '-c') == 'copy'

    def test_cover_art_video(self):
        args = build_ffmpeg_args(EditPlan(inputs=[Path('a.png'), Path('s.mp3')], still_image=True), Path('s.mp4'))
        assert _value(args, '-loop') == '1' and '-shortest' in args and '-tune' in args


class TestYtdlp:
    def test_quality_has_a_fallback(self):
        plan = EditPlan(download_url='https://x.test/v', download_quality='720p')
        args = build_ytdlp_args(plan, Path('.'))
        assert _value(args, '-f').endswith('/best')

    def test_progress_template(self):
        args = build_ytdlp_args(EditPlan(download_url='https://x.test/v'), Path('.'))
        assert 'ffmpegi-dl' in _value(args, '--progress-template')

    def test_output_template_override(self):
        args = build_ytdlp_args(EditPlan(download_url='https://x.test/v'), Path('.'), output_template='mine.%(ext)s')
        assert _value(args, '-o') == 'mine.%(ext)s'


class TestOutputNames:
    @pytest.mark.parametrize('kwargs,name', [
        ({'speed': 2.0}, 'in_faster.mp4'),
        ({'speed': 0.5}, 'in_slower.mp4'),
        ({'reverse': True}, 'in_reversed.mp4'),
        ({'rotate': 90}, 'in_rotated.mp4'),
        ({'flip_h': True}, 'in_flipped.mp4'),
        ({'mute': True}, 'in_muted.mp4'),
        ({'grayscale': True}, 'in_gray.mp4'),
        ({'fps': 60.0}, 'in_60fps.mp4'),
        ({'make_gif': True}, 'in.gif'),
        ({'screenshot': True}, 'in_frame.png'),
        ({'screenshot': True, 'screenshot_at': 90.0}, 'in_frame_1m30.png'),
        ({'screenshot': True, 'screenshot_at': 5.0, 'image_format': 'jpg'}, 'in_frame_5s.jpg'),
        ({'subtitle_mode': 'extract'}, 'in.srt'),
        ({'subtitle_mode': 'burn'}, 'in_subbed.mp4'),
        ({'split_parts': 3}, 'in_part%03d.mp4'),
        ({'compress': True}, 'in_compressed.mp4'),
        ({'target_size_pct': 50.0}, 'in_compressed.mp4'),
        ({'video_codec': 'h265'}, 'in_h265.mp4'),
        ({'video_codec': 'prores'}, 'in_prores.mov'),
    ])
    def test_names(self, kwargs, name):
        assert derive_output_path(_plan(**kwargs), IN) == Path(name)

    def test_frames_go_in_a_folder(self):
        out = derive_output_path(_plan(frames_every=5.0), IN)
        assert out == Path('in_frames') / 'in_%05d.png'

    def test_cover_art_named_after_the_song(self):
        plan = EditPlan(inputs=[Path('cover.jpg'), Path('song.mp3')], still_image=True)
        assert derive_output_path(plan, Path('cover.jpg')) == Path('song.mp4')

    def test_unique_path(self, tmp_path):
        first = tmp_path / 'a.mp4'
        assert unique_path(first) == first
        first.touch()
        assert unique_path(first) == tmp_path / 'a_2.mp4'
        (tmp_path / 'a_2.mp4').touch()
        assert unique_path(first) == tmp_path / 'a_3.mp4'
