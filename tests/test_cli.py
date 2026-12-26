"""Tests for CLI — request/file splitting, output path derivation, and main()."""
from __future__ import annotations
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from cli import split_request_and_files, main, MEDIA_EXTS, _take_output_name, _join_spaced_filenames, _expand_inputs
from output_path import derive_output_path
from models import EditPlan


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _plan(**kwargs) -> EditPlan:
    defaults: dict = {'inputs': [Path('video.mp4')]}
    defaults.update(kwargs)
    return EditPlan(**defaults)


def _mock_check():
    """Patch check_ffmpeg to do nothing."""
    return patch('cli.check_ffmpeg', return_value=None)


# ---------------------------------------------------------------------------
# Token splitting
# ---------------------------------------------------------------------------

class TestSplitRequestAndFiles:
    def test_single_trailing_file_by_ext(self):
        req, files, _ = split_request_and_files(['compress', 'for', 'discord', 'video.mp4'])
        assert req == 'compress for discord'
        assert files == [Path('video.mp4')]

    def test_multiple_trailing_files(self):
        req, files, _ = split_request_and_files(['merge', 'into', 'mkv', 'a.mp4', 'b.mp4'])
        assert req == 'merge into mkv'
        assert files == [Path('a.mp4'), Path('b.mp4')]

    def test_no_files_in_tokens(self):
        req, files, _ = split_request_and_files(['compress', 'for', 'discord'])
        assert req == 'compress for discord'
        assert files == []

    def test_audio_ext_collected(self):
        req, files, _ = split_request_and_files(['rip', 'the', 'audio', 'speech.mkv'])
        assert req == 'rip the audio'
        assert files == [Path('speech.mkv')]

    def test_wav_word_without_dot_not_collected(self):
        # 'wav' has no dot so suffix == '' — should NOT be collected
        req, files, _ = split_request_and_files(['rip', 'audio', 'as', 'wav', 'speech.mkv'])
        assert req == 'rip audio as wav'
        assert files == [Path('speech.mkv')]

    def test_mp4_word_without_dot_not_collected(self):
        req, files, _ = split_request_and_files(['convert', 'to', 'mp4', 'video.avi'])
        assert req == 'convert to mp4'
        assert files == [Path('video.avi')]

    def test_existing_file_without_media_ext_collected(self, tmp_path):
        # A file that exists on disk is collected even without media extension
        f = tmp_path / 'myvideo'
        f.touch()
        req, files, _ = split_request_and_files(['compress', str(f)])
        assert req == 'compress'
        assert files == [f]

    def test_absolute_path_with_media_ext(self):
        req, files, _ = split_request_and_files(['cut', '1:30', '/abs/path/video.mp4'])
        assert req == 'cut 1:30'
        assert files == [Path('/abs/path/video.mp4')]

    def test_empty_tokens(self):
        req, files, _ = split_request_and_files([])
        assert req == ''
        assert files == []

    def test_three_files_for_merge(self):
        req, files, _ = split_request_and_files(
            ['merge', 'these', 'clip1.mp4', 'clip2.mp4', 'clip3.mp4']
        )
        assert req == 'merge these'
        assert len(files) == 3

    def test_request_preserved_with_colons(self):
        # Timestamps in request should not be mistaken for files
        req, files, _ = split_request_and_files(
            ['cut', 'from', '1:30', 'to', '2:45', 'intro.mov']
        )
        assert req == 'cut from 1:30 to 2:45'
        assert files == [Path('intro.mov')]

    def test_file_in_the_middle_of_the_sentence(self):
        req, files, _ = split_request_and_files(['convert', 'video.avi', 'to', 'mp4'])
        assert req == 'convert to mp4'
        assert files == [Path('video.avi')]

    def test_file_first(self):
        req, files, _ = split_request_and_files(['clip.mp4', 'make', 'it', '720p'])
        assert req == 'make it 720p'
        assert files == [Path('clip.mp4')]

    def test_url_without_scheme(self):
        req, files, url = split_request_and_files(['download', 'youtu.be/abc'])
        assert url == 'https://youtu.be/abc'
        assert req == 'download'

    def test_subtitle_and_image_files_are_files(self):
        _, files, _ = split_request_and_files(['add', 'subs.srt', 'logo.png', 'clip.mp4'])
        assert files == [Path('subs.srt'), Path('logo.png'), Path('clip.mp4')]

    def test_decimal_is_not_a_file(self):
        req, files, _ = split_request_and_files(['speed', 'up', '1.5x', 'clip.mp4'])
        assert req == 'speed up 1.5x'


class TestOutputNaming:
    def test_save_as(self):
        tokens, out = _take_output_name(['record', 'my', 'screen', 'save', 'as', 'demo.mp4'])
        assert out == 'demo.mp4'
        assert tokens[-1] == 'mp4'

    def test_called(self):
        _, out = _take_output_name(['record', 'my', 'screen', 'called', 'demo.mp4'])
        assert out == 'demo.mp4'

    def test_to_needs_an_existing_input(self, tmp_path):
        real = tmp_path / 'a.avi'
        real.touch()
        tokens, out = _take_output_name(['convert', str(real), 'to', 'out.mp4'])
        assert out == 'out.mp4'
        assert tokens == ['convert', str(real), 'to', 'mp4']

    def test_to_with_no_input_is_probably_a_typo_for_the_input(self):
        _, out = _take_output_name(['convert', 'to', 'clpi.mp4'])
        assert out is None

    def test_typo_in_the_input_still_gets_a_suggestion(self, tmp_path, monkeypatch, capsys):
        (tmp_path / 'clip.avi').touch()
        monkeypatch.chdir(tmp_path)
        assert main(['convert', 'clp.avi', 'to', 'out.mp4']) == 1
        assert 'Did you mean clip.avi' in capsys.readouterr().err

    def test_call_it(self):
        _, out = _take_output_name(['record', 'my', 'screen', 'call', 'it', 'demo.mp4'])
        assert out == 'demo.mp4'

    def test_existing_file_is_never_taken_as_output(self, tmp_path):
        real = tmp_path / 'b.mp4'
        real.touch()
        _, out = _take_output_name(['save', 'as', str(real)])
        assert out is None


class TestInputExpansion:
    def test_spaced_filename_rejoined(self, tmp_path, monkeypatch):
        (tmp_path / 'my big video.mp4').touch()
        monkeypatch.chdir(tmp_path)
        out = _join_spaced_filenames(['compress', 'my', 'big', 'video.mp4'])
        assert out == ['compress', 'my big video.mp4']

    def test_glob(self, tmp_path, monkeypatch):
        (tmp_path / 'a.mp4').touch()
        (tmp_path / 'b.mp4').touch()
        (tmp_path / 'c.mkv').touch()
        monkeypatch.chdir(tmp_path)
        assert _expand_inputs([Path('*.mp4')]) == [Path('a.mp4'), Path('b.mp4')]

    def test_directory(self, tmp_path):
        (tmp_path / 'a.mp4').touch()
        (tmp_path / 'notes.txt').touch()
        assert _expand_inputs([tmp_path]) == [tmp_path / 'a.mp4']


# ---------------------------------------------------------------------------
# Output path derivation
# ---------------------------------------------------------------------------

class TestDeriveOutputPath:
    def test_trim_only(self):
        plan = _plan(trim_start=0.0, trim_end=30.0)
        assert derive_output_path(plan, Path('video.mp4')) == Path('video_trimmed.mp4')

    def test_resize_only(self):
        plan = _plan(target_resolution='720p')
        assert derive_output_path(plan, Path('video.mkv')) == Path('video_720p.mkv')

    def test_compress_filesize(self):
        plan = _plan(target_filesize_mb=25.0)
        assert derive_output_path(plan, Path('video.mp4')) == Path('video_compressed.mp4')

    def test_compress_preset(self):
        plan = _plan(target_preset='discord')
        assert derive_output_path(plan, Path('video.mp4')) == Path('video_compressed.mp4')

    def test_extract_audio_default_mp3(self):
        plan = _plan(extract_audio=True)
        assert derive_output_path(plan, Path('video.mp4')) == Path('video.mp3')

    def test_extract_audio_wav(self):
        plan = _plan(extract_audio=True, audio_format='wav')
        assert derive_output_path(plan, Path('video.mp4')) == Path('video.wav')

    def test_merge(self):
        plan = _plan(inputs=[Path('a.mp4'), Path('b.mp4')])
        assert derive_output_path(plan, Path('a.mp4')) == Path('merged.mp4')

    def test_merge_with_target_format(self):
        plan = _plan(inputs=[Path('a.mp4'), Path('b.mp4')], target_format='mkv')
        assert derive_output_path(plan, Path('a.mp4')) == Path('merged.mkv')

    def test_trim_plus_convert_uses_target_format(self):
        plan = _plan(trim_start=0.0, trim_end=30.0, target_format='mp4')
        assert derive_output_path(plan, Path('video.mkv')) == Path('video_trimmed.mp4')

    def test_resize_plus_convert_uses_target_format(self):
        plan = _plan(target_resolution='720p', target_format='mp4')
        assert derive_output_path(plan, Path('video.mkv')) == Path('video_720p.mp4')

    def test_compress_plus_convert(self):
        plan = _plan(target_filesize_mb=25.0, target_format='mp4')
        assert derive_output_path(plan, Path('video.mkv')) == Path('video_compressed.mp4')

    def test_trim_priority_over_resize(self):
        plan = _plan(trim_start=0.0, trim_end=30.0, target_resolution='720p')
        assert derive_output_path(plan, Path('video.mp4')) == Path('video_trimmed.mp4')

    def test_trim_priority_over_compress(self):
        plan = _plan(trim_start=0.0, trim_end=30.0, target_filesize_mb=25.0)
        assert derive_output_path(plan, Path('video.mp4')) == Path('video_trimmed.mp4')

    def test_resize_priority_over_compress(self):
        plan = _plan(target_resolution='1080p', target_filesize_mb=25.0)
        assert derive_output_path(plan, Path('video.mp4')) == Path('video_1080p.mp4')

    def test_no_overwrite_guard(self):
        # If input is video.mp3 and extract_audio gives video.mp3, append _out
        plan = _plan(
            inputs=[Path('video.mp3')],
            extract_audio=True,
            audio_format='mp3',
        )
        out = derive_output_path(plan, Path('video.mp3'))
        assert out == Path('video_out.mp3')


# ---------------------------------------------------------------------------
# main() — dry-run, errors, missing file, missing ffmpeg
# ---------------------------------------------------------------------------

class TestDryRun:
    def test_dry_run_returns_zero(self, tmp_path):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            rc = main(['--dry-run', 'compress', str(f)])
        assert rc == 0

    def test_dry_run_prints_ffmpeg_command(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            main(['--dry-run', 'compress', str(f)])
        out = capsys.readouterr().out
        assert 'ffmpeg' in out

    def test_dry_run_does_not_run_ffmpeg(self, tmp_path):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check(), patch('cli.run_ffmpeg') as mock_run:
            main(['--dry-run', 'compress', str(f)])
        mock_run.assert_not_called()

    def test_explicit_output_path_used(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        out = tmp_path / 'result.mp4'
        f.touch()
        with _mock_check():
            main(['--dry-run', '-o', str(out), 'compress', str(f)])
        printed = capsys.readouterr().out
        assert str(out) in printed


class TestClarificationError:
    def test_ambiguous_request_exits_1(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            rc = main(['--dry-run', 'make it smaller', str(f)])
        assert rc == 1
        assert 'Error:' in capsys.readouterr().err

    def test_error_reason_printed(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            main(['--dry-run', 'make it smaller', str(f)])
        err = capsys.readouterr().err
        assert len(err.strip()) > 0

    def test_unrecognised_request_exits_1(self, tmp_path):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            rc = main(['--dry-run', 'xyzzy frobulate', str(f)])
        assert rc == 1


class TestMissingFile:
    def test_nonexistent_file_exits_1(self, capsys):
        rc = main(['--dry-run', 'compress', 'ghost.mp4'])
        assert rc == 1
        assert 'not found' in capsys.readouterr().err.lower()

    def test_error_message_includes_path(self, capsys):
        main(['--dry-run', 'compress', 'ghost.mp4'])
        assert 'ghost.mp4' in capsys.readouterr().err


class TestMissingFFmpeg:
    def test_missing_ffmpeg_exits_1(self, tmp_path):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with patch('cli.check_ffmpeg', side_effect=SystemExit('ffmpeg not found')):
            rc = main(['--dry-run', 'compress', str(f)])
        assert rc == 1

    def test_missing_ffmpeg_prints_message(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with patch('cli.check_ffmpeg', side_effect=SystemExit('ffmpeg not found. Install with: winget install Gyan.FFmpeg')):
            main(['--dry-run', 'compress', str(f)])
        assert 'ffmpeg' in capsys.readouterr().err.lower()


class TestNoRequest:
    def test_no_tokens_exits_1(self):
        rc = main([])
        assert rc == 1

    def test_only_file_no_request_exits_1(self, tmp_path):
        f = tmp_path / 'clip.mp4'
        f.touch()
        rc = main([str(f)])
        assert rc == 1

    def test_only_file_says_what_to_do(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        main([str(f)])
        assert 'Tell me what to do' in capsys.readouterr().err


class TestDidYouMean:
    def test_flag_typo(self, capsys):
        with pytest.raises(SystemExit):
            main(['--dryrun', 'compress', 'a.mp4'])
        assert '--dry-run' in capsys.readouterr().err

    def test_file_typo(self, tmp_path, monkeypatch, capsys):
        (tmp_path / 'holiday.mp4').touch()
        monkeypatch.chdir(tmp_path)
        assert main(['compress', 'holidya.mp4']) == 1
        assert 'Did you mean holiday.mp4' in capsys.readouterr().err

    def test_file_with_wrong_extension(self, tmp_path, monkeypatch, capsys):
        (tmp_path / 'holiday.mkv').touch()
        monkeypatch.chdir(tmp_path)
        assert main(['compress', 'holiday.mp4']) == 1
        assert 'holiday.mkv' in capsys.readouterr().err

    def test_file_typo_accepted_when_interactive(self, tmp_path, monkeypatch):
        (tmp_path / 'holiday.mp4').touch()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr('cli._is_interactive', lambda: True)
        monkeypatch.setattr('builtins.input', lambda _: 'y')
        with _mock_check():
            assert main(['--dry-run', 'compress', 'holidya.mp4']) == 0

    def test_ambiguous_word_lists_options(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            assert main(['convert', 'to', 'mp5', str(f)]) == 1
        err = capsys.readouterr().err
        assert 'mp3' in err and 'mp4' in err

    def test_ambiguous_word_picked_interactively(self, tmp_path, monkeypatch, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        monkeypatch.setattr('cli._is_interactive', lambda: True)
        monkeypatch.setattr('builtins.input', lambda _: '2')
        with _mock_check():
            assert main(['--dry-run', 'convert', 'to', 'mp5', str(f)]) == 0
        assert 'clip' in capsys.readouterr().out

    def test_vague_request_picked_interactively(self, tmp_path, monkeypatch, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        monkeypatch.setattr('cli._is_interactive', lambda: True)
        monkeypatch.setattr('builtins.input', lambda _: '2')  # smaller filesize
        with _mock_check():
            assert main(['--dry-run', 'make', 'it', 'smaller', str(f)]) == 0
        assert 'clip_compressed' in capsys.readouterr().out

    def test_unknown_request_suggests_examples(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            assert main(['wobble', 'the', 'colours', str(f)]) == 1
        err = capsys.readouterr().err
        assert "couldn't understand" in err
        assert '--examples' in err

    def test_exit_code_is_always_small(self, tmp_path):
        f = tmp_path / 'clip.mp4'
        f.write_bytes(b'not a video')
        with _mock_check():
            assert main(['-q', 'make', 'it', '144p', str(f)]) == 1

    def test_correction_is_announced(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            assert main(['--dry-run', 'comprss', str(f)]) == 0
        assert 'comprss -> compress' in capsys.readouterr().err

    def test_strict_turns_correction_off(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            main(['--dry-run', '--strict', 'revese', 'it', str(f)])
        assert 'revese ->' not in capsys.readouterr().err


class TestFlagPlacement:
    @pytest.mark.parametrize('argv', [
        ['-n', 'make', 'it', '144p', '{f}'],
        ['make', 'it', '144p', '-n', '{f}'],
        ['make', 'it', '144p', '{f}', '-n'],
        ['make', '-n', 'it', '144p', '{f}'],
    ])
    def test_flags_work_anywhere(self, tmp_path, capsys, argv):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            assert main([a.format(f=f) for a in argv]) == 0
        assert 'scale=-2:144' in capsys.readouterr().out

    def test_output_flag_mid_sentence(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            assert main(['make', 'it', '144p', '-o', 'mine.mp4', '-n', str(f)]) == 0
        assert 'mine.mp4' in capsys.readouterr().out


class TestInfoFlags:
    def test_examples(self, capsys):
        assert main(['--examples']) == 0
        assert 'ffmpegi speed it up 2x' in capsys.readouterr().out

    def test_presets(self, capsys):
        assert main(['--presets']) == 0
        out = capsys.readouterr().out
        assert 'discord' in out and '10 MB' in out

    def test_version(self, capsys):
        with pytest.raises(SystemExit) as exc:
            main(['--version'])
        assert exc.value.code == 0
        assert 'ffmpegi' in capsys.readouterr().out


class TestWarnings:
    def test_ignored_part_is_reported(self, tmp_path, capsys):
        f = tmp_path / 'clip.mp4'
        f.touch()
        with _mock_check():
            assert main(['--dry-run', 'convert', 'to', 'mkv', 'and', 'add', 'some', 'sparkles', str(f)]) == 0
        assert "Ignored 'add some sparkles'" in capsys.readouterr().err
