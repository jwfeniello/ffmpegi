from __future__ import annotations
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

from progress import ProgressBar
from probe import format_size


_TIME_RE = re.compile(r'time=(\d{2}:\d{2}:\d{2}(?:\.\d+)?)')
_SPEED_RE = re.compile(r'speed=\s*([\d.e+-]+)x')
_SIZE_RE = re.compile(r'(?:L?size)=\s*(\d+)\s*[kK]i?B')
_LINE_SPLIT_RE = re.compile(rb'[\r\n]+')

# (what ffmpeg says, what that means for the person running this)
_ERROR_HINTS: list[tuple[re.Pattern, str]] = [
    (re.compile(r'No space left on device', re.I), "The disk is full."),
    (re.compile(r'Permission denied', re.I), "Permission denied. Is the file open in another program?"),
    (re.compile(r'Invalid data found when processing input', re.I), "That file isn't readable as media. It may be damaged or not really a video."),
    (re.compile(r'does not contain any stream|Output file .* does not contain', re.I), "There's nothing to write: that file doesn't have the stream this needs."),
    (re.compile(r"Stream map '.*' matches no streams|matches no streams", re.I), "That file doesn't have the stream this needs."),
    (re.compile(r'(?:Unknown encoder|Encoder .* not found)', re.I), "Your FFmpeg build doesn't include that encoder. A full build from gyan.dev or BtbN has it."),
    (re.compile(r'Subtitle encoding currently only possible from text to text', re.I), "The source has picture-based subtitles that can't be converted. Add 'remove the subtitles' to the request."),
    (re.compile(r'nvcuvid|nvenc|No NVENC capable|Cannot load nvEncodeAPI|OpenEncodeSessionEx', re.I), "The NVIDIA encoder isn't available on this machine."),
    (re.compile(r'(?:amf|AMF).*(?:fail|error)|DLL amfrt64.dll failed', re.I), "The AMD encoder isn't available on this machine."),
    (re.compile(r'(?:qsv|MFX|mfx).*(?:fail|error|unsupported)|Error initializing an internal MFX session', re.I), "The Intel encoder isn't available on this machine."),
    (re.compile(r'Could not find tag for codec|codec not currently supported in container|incompatible with', re.I), "That container can't hold those streams without re-encoding. Drop 'without re-encoding', or pick another format."),
    (re.compile(r'not divisible by 2', re.I), "The encoder needs even width and height. Try a size made of even numbers."),
    (re.compile(r'Cannot find a valid font|Could not load font', re.I), "FFmpeg couldn't find a font for the text."),
    (re.compile(r'Unable to open .*\.(?:srt|ass|vtt)|Error opening .*subtitle', re.I), "FFmpeg couldn't read the subtitle file."),
    (re.compile(r'Could not enumerate|Could not find audio only device|I/O error.*dshow', re.I), "That capture device isn't available."),
    (re.compile(r'No such file or directory', re.I), "A file it needed couldn't be found."),
]


def _hms_to_secs(hms: str) -> float:
    parts = hms.split(':')
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])


def _secs_to_hms(secs: float) -> str:
    h = int(secs // 3600)
    m = int((secs % 3600) // 60)
    s = secs % 60
    return f"{h:02d}:{m:02d}:{s:05.2f}"


def explain_ffmpeg_error(lines: list[str]) -> str | None:
    """A plain-English reading of ffmpeg's error output, if there is one."""
    text = '\n'.join(lines)
    for pattern, hint in _ERROR_HINTS:
        if pattern.search(text):
            return hint
    return None


def _remove_partial(path_str: str) -> None:
    """Delete an output left half-written, unless it's a pattern or the null sink."""
    if path_str == '-' or '%' in path_str:
        return
    try:
        os.remove(path_str)
    except OSError:
        pass


def _read_lines(stream):
    """Yield text lines from a binary stream, treating \\r as a line end as well as \\n.

    Decoded here rather than by Popen(text=True): filenames in FFmpeg's output are
    UTF-8, and decoding them as the Windows code page would crash on the first emoji.
    """
    buf = b''
    while True:
        chunk = stream.read1(4096) if hasattr(stream, 'read1') else stream.read(4096)
        if not chunk:
            break
        buf += chunk
        parts = _LINE_SPLIT_RE.split(buf)
        buf = parts.pop()
        for part in parts:
            if part.strip():
                yield part.decode('utf-8', 'replace').strip()
    if buf.strip():
        yield buf.decode('utf-8', 'replace').strip()


def run_ytdlp(args: list[str], quiet: bool = False) -> tuple[int, str]:
    """Run yt-dlp and capture stdout (the downloaded filepath line).

    stderr carries the progress lines, which drive our own bar, and anything else
    yt-dlp has to say, which passes straight through.
    Returns (exit_code, captured_stdout_stripped).
    """
    proc = subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None and proc.stderr is not None

    captured: list[bytes] = []
    reader = threading.Thread(target=lambda: captured.append(proc.stdout.read()), daemon=True)
    reader.start()

    bar = ProgressBar(label='Downloading', unit='bytes', enabled=not quiet)
    try:
        for line in _read_lines(proc.stderr):
            if line.startswith('ffmpegi-dl|'):
                fields = line.split('|')[1:]
                numbers = [_number(f) for f in fields] + [None] * 5
                done, total, estimate, speed, eta = numbers[:5]
                if total or estimate:
                    bar.total = total or estimate
                if done is not None:
                    rate = f'{format_size(speed)}/s' if speed else None
                    bar.update(done, rate=rate, eta=eta)
            else:
                bar.clear_line()
                print(line, file=sys.stderr, flush=True)
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait()
        bar.finish(success=False)
        print('\nCancelled.', file=sys.stderr)
        return 130, ''
    bar.finish(success=proc.returncode == 0)
    reader.join()
    out = b''.join(captured).decode('utf-8', 'replace')
    return proc.returncode, out.strip()


def _number(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def run_ffmpeg(
    args: list[str],
    video_duration: float | None = None,
    verbose: bool = False,
    label: str = 'Encoding',
    quiet: bool = False,
    recording: bool = False,
    show_errors: bool = True,
) -> int:
    """Run ffmpeg with a progress bar.

    Returns ffmpeg's exit code (130 if the user cancelled).
    On failure (non-zero exit) prints a plain-English reason when there is one and
    the end of ffmpeg's output, unless verbose mode already showed it all.
    Ctrl+C stops the run and removes the half-written file, except when recording,
    where it's how you say "done" and ffmpeg gets to finish the file.
    """
    proc = subprocess.Popen(
        args,
        stdin=subprocess.PIPE if recording else subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    assert proc.stderr is not None

    last_lines: list[str] = []
    bar = ProgressBar(total=video_duration, label=label, enabled=not quiet)
    cancelled = False

    try:
        for line in _read_lines(proc.stderr):
            m = _TIME_RE.search(line)
            if m:
                speed = _SPEED_RE.search(line)
                size = _SIZE_RE.search(line)
                rate = f'{float(speed.group(1)):.1f}x' if speed else None
                extra = format_size(int(size.group(1)) * 1024) if size and int(size.group(1)) else None
                done = _hms_to_secs(m.group(1))
                eta = None
                if speed and video_duration and float(speed.group(1)) > 0:
                    eta = max(0.0, (video_duration - done) / float(speed.group(1)))
                bar.update(done, rate=rate, eta=eta, extra=extra)
                continue
            last_lines.append(line)
            if len(last_lines) > 25:
                last_lines.pop(0)
            if verbose:
                bar.clear_line()
                print(line, file=sys.stderr)
        proc.wait()
    except KeyboardInterrupt:
        cancelled = True
        if recording:
            # "q" is FFmpeg's own clean stop.  It may have had the console's Ctrl+C
            # as well, but only a finished file is playable, so make sure.
            try:
                proc.stdin.write(b'q')
                proc.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=15)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                proc.kill()
                proc.wait()
        else:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    bar.finish(success=proc.returncode == 0 and not cancelled)

    if recording and cancelled:
        return 0
    if cancelled:
        if len(args) > 1:
            _remove_partial(args[-1])
        print('Cancelled.', file=sys.stderr)
        return 130

    if proc.returncode != 0:
        if len(args) > 1:
            _remove_partial(args[-1])
        if show_errors:
            hint = explain_ffmpeg_error(last_lines)
            if hint:
                print(f'Error: {hint}', file=sys.stderr)
            if not verbose:
                print("\nFFmpeg error output:", file=sys.stderr)
                for line in last_lines[-8:]:
                    print(line, file=sys.stderr)

    return proc.returncode
