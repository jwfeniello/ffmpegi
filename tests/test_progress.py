"""The progress bar, the runner around it, and its error messages."""
from __future__ import annotations
import io
import subprocess
import sys

import pytest

import runner
from probe import MediaInfo, describe_media, format_size, probe
from progress import ProgressBar, fmt_clock
from runner import explain_ffmpeg_error, _read_lines


class _Tty(io.StringIO):
    encoding = 'utf-8'

    def isatty(self) -> bool:
        return True


class _AsciiTty(_Tty):
    encoding = 'cp437'


class _LatinTty(_Tty):
    encoding = 'ascii'


class _Pipe(io.StringIO):
    encoding = 'utf-8'

    def isatty(self) -> bool:
        return False


def _last_frame(stream: io.StringIO) -> str:
    return stream.getvalue().split('\r')[-1]


class TestBar:
    def _bar(self, stream=None, total=100.0, **kwargs) -> ProgressBar:
        bar = ProgressBar(total=total, stream=stream or _Tty(), **kwargs)
        bar.last_draw = -1.0
        return bar

    def test_shows_percent_and_times(self):
        stream = _Tty()
        bar = self._bar(stream)
        bar.update(50.0, rate='2.0x', eta=25.0)
        frame = _last_frame(stream)
        assert '50%' in frame and '00:50/01:40' in frame and '2.0x' in frame and 'ETA 00:25' in frame

    def test_bar_fills_in_proportion(self):
        stream = _Tty()
        bar = self._bar(stream)
        bar.update(50.0)
        frame = _last_frame(stream)
        assert frame.count('█') == pytest.approx(frame.count('░'), abs=1)

    def test_falls_back_to_ascii(self):
        stream = _LatinTty()
        bar = self._bar(stream)
        bar.update(50.0)
        frame = _last_frame(stream)
        assert '#' in frame and '█' not in frame

    def test_never_passes_100(self):
        stream = _Tty()
        bar = self._bar(stream)
        bar.update(500.0)
        assert '100%' in _last_frame(stream)

    def test_finish_lands_on_100_with_a_newline(self):
        stream = _Tty()
        bar = self._bar(stream)
        bar.update(50.0)
        bar.finish()
        assert '100%' in stream.getvalue()
        assert stream.getvalue().endswith('\n')

    def test_failed_run_does_not_claim_100(self):
        stream = _Tty()
        bar = self._bar(stream)
        bar.update(50.0)
        bar.finish(success=False)
        assert '100%' not in stream.getvalue()

    def test_unknown_total_shows_a_clock(self):
        stream = _Tty()
        bar = self._bar(stream, total=None)
        bar.update(75.0, rate='1.5x')
        frame = _last_frame(stream)
        assert '01:15' in frame and '1.5x' in frame and '%' not in frame

    def test_shorter_frame_overwrites_a_longer_one(self):
        stream = _Tty()
        bar = self._bar(stream)
        bar.update(50.0, rate='12.5x', eta=100.0, extra='12.0 MB')
        bar.last_draw = -1.0
        long_len = bar.last_width
        bar.update(51.0)
        assert len(_last_frame(stream)) >= long_len

    def test_fits_a_narrow_terminal(self, monkeypatch):
        monkeypatch.setattr('shutil.get_terminal_size', lambda fallback=None: __import__('os').terminal_size((40, 24)))
        stream = _Tty()
        bar = self._bar(stream, label='A rather long label here')
        bar.update(50.0, rate='2.0x', eta=25.0)
        assert len(_last_frame(stream)) < 40

    def test_piped_output_logs_every_ten_percent(self):
        stream = _Pipe()
        bar = ProgressBar(total=100.0, stream=stream, label='Encoding')
        for i in range(0, 101):
            bar.update(float(i))
        bar.finish()
        lines = stream.getvalue().strip().splitlines()
        assert lines[0] == 'Encoding: 0%'
        assert lines[-1] == 'Encoding: 100%'
        assert len(lines) == 11
        assert '\r' not in stream.getvalue()

    def test_disabled_writes_nothing(self):
        stream = _Tty()
        bar = ProgressBar(total=100.0, stream=stream, enabled=False)
        bar.update(50.0)
        bar.finish()
        assert stream.getvalue() == ''

    def test_bytes_mode(self):
        stream = _Tty()
        bar = self._bar(stream, total=10 * 1024 * 1024, unit='bytes')
        bar.update(5 * 1024 * 1024, rate='1.0 MB/s')
        frame = _last_frame(stream)
        assert '5.0 MB/10.0 MB' in frame and '1.0 MB/s' in frame

    def test_clear_line(self):
        stream = _Tty()
        bar = self._bar(stream)
        bar.update(50.0)
        bar.clear_line()
        assert stream.getvalue().endswith('\r')


@pytest.mark.parametrize('secs,text', [
    (0, '00:00'), (65, '01:05'), (3661, '1:01:01'), (None, '--:--'), (-5, '--:--'),
])
def test_fmt_clock(secs, text):
    assert fmt_clock(secs) == text


@pytest.mark.parametrize('size,text', [
    (500, '500 B'), (2048, '2 KB'), (5 * 1024 * 1024, '5.0 MB'), (3 * 1024 ** 3, '3.0 GB'),
])
def test_format_size(size, text):
    assert format_size(size) == text


class TestErrorHints:
    @pytest.mark.parametrize('line,fragment', [
        ('clip.mp4: Invalid data found when processing input', "isn't readable"),
        ('Stream map \'0:a\' matches no streams.', "doesn't have the stream"),
        ('Unknown encoder \'libfoo\'', "doesn't include that encoder"),
        ('Error: No space left on device', 'disk is full'),
        ('out.mp4: Permission denied', 'Permission denied'),
        ('Cannot load nvEncodeAPI64.dll', 'NVIDIA'),
        ('width not divisible by 2 (641x361)', 'even'),
        ('Subtitle encoding currently only possible from text to text or bitmap to bitmap', 'picture-based'),
    ])
    def test_known_errors(self, line, fragment):
        assert fragment in explain_ffmpeg_error(['some noise', line])

    def test_unknown_error(self):
        assert explain_ffmpeg_error(['something nobody has seen']) is None


class TestLineReader:
    def test_carriage_returns_split_lines(self):
        stream = io.BytesIO(b'frame=1 time=00:00:01.00\rframe=2 time=00:00:02.00\rdone\n')
        assert list(_read_lines(stream)) == ['frame=1 time=00:00:01.00', 'frame=2 time=00:00:02.00', 'done']

    def test_non_utf8_does_not_crash(self):
        assert list(_read_lines(io.BytesIO(b'caf\xe9\n'))) == ['caf�']

    def test_emoji_filename(self):
        assert list(_read_lines(io.BytesIO('clip 🎬.mp4\n'.encode()))) == ['clip 🎬.mp4']


class _FakeProcess:
    def __init__(self, stderr: bytes, returncode: int = 0) -> None:
        self.stderr = io.BytesIO(stderr)
        self.stdout = io.BytesIO(b'')
        self.stdin = io.BytesIO()
        self.returncode = returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


class TestRunFfmpeg:
    def test_reports_failure_with_a_hint(self, monkeypatch, capsys, tmp_path):
        partial = tmp_path / 'partial.mp4'
        partial.write_bytes(b'half')
        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: _FakeProcess(b'Invalid data found when processing input\n', 1))
        rc = runner.run_ffmpeg(['ffmpeg', str(partial)])
        err = capsys.readouterr().err
        assert rc == 1
        assert "isn't readable" in err and 'Invalid data' in err
        assert not partial.exists()

    def test_verbose_shows_everything_once(self, monkeypatch, capsys):
        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: _FakeProcess(b'one\ntwo\n', 1))
        runner.run_ffmpeg(['ffmpeg', 'nowhere.mp4'], verbose=True)
        err = capsys.readouterr().err
        assert err.count('one') == 1

    def test_ctrl_c_cancels_and_cleans_up(self, monkeypatch, capsys, tmp_path):
        partial = tmp_path / 'partial.mp4'
        partial.write_bytes(b'half')

        class Interrupting(_FakeProcess):
            def __init__(self):
                super().__init__(b'')
                self.stderr = self

            def read1(self, _):
                raise KeyboardInterrupt

        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: Interrupting())
        assert runner.run_ffmpeg(['ffmpeg', str(partial)]) == 130
        assert 'Cancelled' in capsys.readouterr().err
        assert not partial.exists()

    def test_ctrl_c_while_recording_keeps_the_file(self, monkeypatch, tmp_path):
        recording = tmp_path / 'screen.mp4'
        recording.write_bytes(b'footage')

        class Interrupting(_FakeProcess):
            def __init__(self):
                super().__init__(b'')
                self.stderr = self

            def read1(self, _):
                raise KeyboardInterrupt

        proc = Interrupting()
        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: proc)
        assert runner.run_ffmpeg(['ffmpeg', str(recording)], recording=True) == 0
        assert recording.exists()
        assert proc.stdin.getvalue() == b'q'

    def test_pattern_outputs_are_not_deleted(self, monkeypatch):
        removed = []
        monkeypatch.setattr(runner.os, 'remove', removed.append)
        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: _FakeProcess(b'bad\n', 1))
        runner.run_ffmpeg(['ffmpeg', 'part%03d.mp4'], show_errors=False)
        assert removed == []


class TestRunYtdlp:
    def test_progress_lines_are_consumed_and_others_pass_through(self, monkeypatch, capsys):
        err = (
            b'ffmpegi-dl|1048576|2097152|NA|524288|2\n'
            b'WARNING: something worth reading\n'
            b'ffmpegi-dl|2097152|2097152|NA|524288|0\n'
        )

        class Proc(_FakeProcess):
            def __init__(self):
                super().__init__(err)
                self.stdout = io.BytesIO(b'/tmp/video.mp4\n')

        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: Proc())
        rc, out = runner.run_ytdlp(['yt-dlp'])
        captured = capsys.readouterr().err
        assert rc == 0
        assert out == '/tmp/video.mp4'
        assert 'WARNING: something worth reading' in captured
        assert 'ffmpegi-dl' not in captured


class TestProbeSummary:
    def test_summary(self):
        info = MediaInfo(
            path=__import__('pathlib').Path('a.mp4'), duration=90.5, width=1920, height=1080, fps=29.97,
            has_video=True, has_audio=True, video_codec='h264', audio_codec='aac', audio_rate=48000,
            audio_channels=2, bitrate_kbps=4000, size_bytes=45_000_000, subtitle_codecs=('mov_text',),
        )
        text = describe_media(info)
        for fragment in ('1920x1080', 'h264', '29.97 fps', 'aac', '48 kHz', 'stereo', '1:30', '4000 kbps', 'mov_text'):
            assert fragment in text

    def test_missing_ffprobe_is_not_a_crash(self, monkeypatch, tmp_path):
        def missing(*args, **kwargs):
            raise FileNotFoundError('ffprobe')
        monkeypatch.setattr(subprocess, 'run', missing)
        assert probe(tmp_path / 'a.mp4') is None
