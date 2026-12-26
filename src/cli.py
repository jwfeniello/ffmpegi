from __future__ import annotations
import argparse
import dataclasses
import glob
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

# Ensure project root (vocabulary.py) and src/ (models, parser, …) are importable
# whether running from source or as a PyInstaller bundle.
if getattr(sys, 'frozen', False):
    _bundle = Path(sys._MEIPASS)  # type: ignore[attr-defined]
    sys.path.insert(0, str(_bundle / 'src'))
    sys.path.insert(0, str(_bundle))
else:
    _root = Path(__file__).parent.parent
    sys.path.insert(0, str(Path(__file__).parent))  # src/
    sys.path.insert(0, str(_root))                   # project root

from parser import parse                             # noqa: E402
from normalize import normalize                      # noqa: E402
from builder import (                                # noqa: E402
    build_jobs, build_ytdlp_args, get_video_duration, size_target_mb, PRESET_LIMITS,
)
from models import EditPlan, ClarificationError      # noqa: E402
from output_path import derive_output_path, unique_path  # noqa: E402
from runner import run_ffmpeg, run_ytdlp             # noqa: E402
from ffmpeg_check import check_ffmpeg, check_ytdlp, detect_gpu  # noqa: E402
from probe import probe, describe_media, format_size, MediaInfo  # noqa: E402
from describe import describe_plan                   # noqa: E402
from spelling import suggest_commands, suggest_word  # noqa: E402
from vocabulary import (                             # noqa: E402
    VERSION, EXAMPLE_COMMANDS,
    VIDEO_EXTS, AUDIO_EXTS, IMAGE_EXTS, SUBTITLE_EXTS,
)
from screen_capture import (                         # noqa: E402
    list_audio_devices, build_record_args, default_output_path,
)

MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS
# Everything that can be named on the command line.
FILE_EXTS = MEDIA_EXTS | IMAGE_EXTS | SUBTITLE_EXTS

_URL_RE = re.compile(
    r'^(?:https?://|www\.|(?:m\.)?youtube\.com/|youtu\.be/|twitch\.tv/|(?:www\.)?twitter\.com/|x\.com/|'
    r'vimeo\.com/|(?:www\.)?reddit\.com/|(?:www\.)?tiktok\.com/|(?:www\.)?instagram\.com/)',
    re.IGNORECASE,
)
_NEGATIVE_DB_RE = re.compile(r'^-(\d+(?:\.\d+)?\s*db)$', re.IGNORECASE)
_NAMING_WORDS = ('called', 'named', 'name', 'output', 'filename')
_DESTINATION_WORDS = ('to', 'as', 'into')
_GLOB_RE = re.compile(r'[*?\[]')

_interactive_override: bool | None = None


def _is_interactive() -> bool:
    if _interactive_override is not None:
        return _interactive_override
    return sys.stdin.isatty() and sys.stderr.isatty()


def _exists(path: Path) -> bool:
    """Path.exists(), but odd tokens like '1:30' can raise on Windows."""
    try:
        return path.exists()
    except (OSError, ValueError):
        return False


def _is_url(token: str) -> bool:
    return bool(_URL_RE.match(token))


def _full_url(token: str) -> str:
    return token if token.lower().startswith(('http://', 'https://')) else f'https://{token}'


def _looks_like_file(token: str) -> bool:
    """A token that names a file wherever it appears in the sentence."""
    if _is_url(token):
        return False
    try:
        path = Path(token)
    except ValueError:
        return False
    if path.suffix.lower() in FILE_EXTS:
        return True
    # Directories and pathy things need a separator, or "to" could match a folder called "to".
    if ('/' in token or '\\' in token) and _exists(path):
        return True
    return token in ('.', '..')


def split_request_and_files(
    tokens: list[str],
) -> tuple[str, list[Path], str | None]:
    """Split tokens into (request_text, input_files, url).

    URL detection: the first token that looks like a URL is treated as the
    download URL and removed before the file-walk.

    File detection: tokens with a recognised media extension count wherever they
    sit ("convert clip.avi to mp4"), as do real paths.  Then walk from the right:
    any token that exists on disk is a file too.  Everything else is the request.
    """
    url: str | None = None
    non_url_tokens: list[str] = []
    for tok in tokens:
        if _is_url(tok) and url is None:
            url = _full_url(tok)
        else:
            non_url_tokens.append(tok)

    is_file = [_looks_like_file(tok) for tok in non_url_tokens]
    i = len(non_url_tokens) - 1
    while i >= 0:
        if is_file[i]:
            i -= 1
        elif _exists(Path(non_url_tokens[i])):
            is_file[i] = True
            i -= 1
        else:
            break

    files = [Path(t) for t, flag in zip(non_url_tokens, is_file) if flag]
    words = [t if ' ' not in t else f'"{t}"' for t, flag in zip(non_url_tokens, is_file) if not flag]
    return ' '.join(words), files, url


def _take_output_name(tokens: list[str]) -> tuple[list[str], str | None]:
    """Find an output file named in the sentence: "save as demo.mp4", "clip.avi to out.mp4".

    The file's extension stays in the request, so "to out.mp4" still means "to mp4".
    """
    def named_file(index: int) -> bool:
        tok = tokens[index]
        return (
            not _is_url(tok) and Path(tok).suffix.lower() in FILE_EXTS
            and not _exists(Path(tok)) and not _GLOB_RE.search(tok)
        )

    for i in range(1, len(tokens)):
        if not named_file(i):
            continue
        prev = tokens[i - 1].lower()
        says_save = prev in _NAMING_WORDS or (
            prev == 'as' and i >= 2 and tokens[i - 2].lower() == 'save'
        ) or (prev == 'it' and i >= 2 and tokens[i - 2].lower() in ('call', 'name'))
        # "to out.mp4" is only an output if something else is the input.  That input may
        # be a typo, which the missing-file check then gets to suggest a fix for.
        has_input = any(_looks_like_file(t) for j, t in enumerate(tokens) if j != i)
        if says_save or (prev in _DESTINATION_WORDS and has_input):
            ext = Path(tokens[i]).suffix.lstrip('.').lower()
            return tokens[:i] + [ext] + tokens[i + 1:], tokens[i]
    return tokens, None


def _join_spaced_filenames(tokens: list[str]) -> list[str]:
    """Rejoin an unquoted filename with spaces, if the joined name is a real file."""
    out = list(tokens)
    i = 0
    while i < len(out):
        tok = out[i]
        if Path(tok).suffix.lower() in FILE_EXTS and not _exists(Path(tok)):
            for start in range(i - 1, max(-1, i - 8), -1):
                candidate = ' '.join(out[start:i + 1])
                if _exists(Path(candidate)):
                    out[start:i + 1] = [candidate]
                    i = start
                    break
        i += 1
    return out


def _expand_inputs(files: list[Path]) -> list[Path]:
    """Expand globs (Windows shells leave them to us) and directories."""
    expanded: list[Path] = []
    for f in files:
        text = str(f)
        if _GLOB_RE.search(text) and not _exists(f):
            matches = sorted(Path(m) for m in glob.glob(text))
            expanded.extend(m for m in matches if m.is_file())
        elif f.is_dir():
            expanded.extend(sorted(
                c for c in f.iterdir() if c.is_file() and c.suffix.lower() in MEDIA_EXTS
            ))
        else:
            expanded.append(f)
    return expanded


def _cwd_media_files() -> list[Path]:
    return sorted(
        f for f in Path.cwd().iterdir()
        if f.is_file() and f.suffix.lower() in MEDIA_EXTS
    )


def _print_plan(plan: EditPlan) -> None:
    print("EditPlan:")
    for f in dataclasses.fields(plan):
        val = getattr(plan, f.name)
        if val not in (None, False, []):
            print(f"  {f.name}: {val}")


class _FriendlyParser(argparse.ArgumentParser):
    """argparse, with a suggestion when a flag is misspelled."""

    def error(self, message: str):
        flags = [opt for action in self._actions for opt in action.option_strings if opt.startswith('--')]
        m = re.search(r'unrecognized arguments: (\S+)', message)
        if m:
            guess = suggest_word(m.group(1), flags, cutoff=60)
            if guess:
                self.exit(2, f"Error: unknown flag {m.group(1)}. Did you mean {guess}?\n")
            self.exit(2, f"Error: unknown flag {m.group(1)}. See ffmpegi --help.\n")
        super().error(message)


def _build_arg_parser() -> argparse.ArgumentParser:
    p = _FriendlyParser(
        prog='ffmpegi',
        description='Natural-language FFmpeg wrapper — no quotes required.',
        epilog=(
            'Examples:\n'
            '  ffmpegi compress for discord clip.mp4\n'
            '  ffmpegi cut from 1:30 to 2:45 and make it 720p intro.mov\n'
            '  ffmpegi speed it up 2x and remove the audio clip.mp4\n'
            '  ffmpegi merge these into mkv a.mp4 b.mp4 c.mp4\n'
            '  ffmpegi convert to mp4 *.avi\n'
            '  ffmpegi rip the audio as wav speech.mkv\n'
            '\n'
            'More: ffmpegi --examples'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument('-o', '--output', metavar='PATH', help='Explicit output path (a folder when batch processing)')
    p.add_argument('-n', '--dry-run', action='store_true', dest='dry_run',
                   help='Print the FFmpeg command without executing')
    p.add_argument('-y', '--yes', action='store_true',
                   help='Overwrite existing output without asking')
    p.add_argument('-q', '--quiet', action='store_true',
                   help='No progress bar or status lines')
    p.add_argument('--explain', action='store_true',
                   help='Print the parsed EditPlan before running')
    p.add_argument('-v', '--verbose', action='store_true',
                   help='Show parser internals and full FFmpeg stderr')
    p.add_argument('--strict', action='store_true',
                   help="Don't correct spelling")
    p.add_argument('--examples', action='store_true', help='Show example requests by category')
    p.add_argument('--presets', action='store_true', help='Show presets and their limits')
    p.add_argument('--version', action='version', version=f'ffmpegi {VERSION}')
    p.add_argument('tokens', nargs='*', metavar='WORD|FILE',
                   help='Request text words and/or input file paths (mixed freely)')
    return p


def _has_post_download_ffmpeg_ops(plan: EditPlan) -> bool:
    """Return True if the plan has ffmpeg operations to run after yt-dlp.

    trim_start/trim_end are excluded — they are consumed by yt-dlp
    --download-sections and cleared by build_ytdlp_args().
    """
    skip = {
        'inputs', 'trim_start', 'trim_end', 'corrections', 'warnings',
        'record_screen', 'record_audio_device', 'record_duration', 'record_audio',
        'stream_copy', 'hw_accel', 'encoder_speed',
    }
    for f in dataclasses.fields(plan):
        if f.name in skip or f.name.startswith('download_'):
            continue
        if getattr(plan, f.name) not in (None, False, [], 0):
            return True
    return False


def _fmt_cmd(args: list[str]) -> str:
    if sys.platform == 'win32':
        return subprocess.list2cmdline([str(a) for a in args])
    return ' '.join(shlex.quote(str(a)) for a in args)


def _status(args: argparse.Namespace, message: str) -> None:
    if not args.quiet:
        print(message, file=sys.stderr, flush=True)


def _say_corrections(args: argparse.Namespace, plan: EditPlan) -> None:
    if plan.corrections:
        fixes = ', '.join(f"{old} -> {new}" for old, new in plan.corrections)
        _status(args, f"Did you mean: {fixes}? Going with that. (--strict turns this off)")


def _say_warnings(args: argparse.Namespace, plan: EditPlan) -> None:
    for warning in plan.warnings:
        print(f"Note: {warning}", file=sys.stderr, flush=True)


def _print_examples() -> None:
    category = None
    for cat, request in EXAMPLE_COMMANDS:
        if cat != category:
            print(f'\n{cat}')
            category = cat
        suffix = '' if 'http' in request or '.mp4' in request else ' clip.mp4'
        print(f'  ffmpegi {request}{suffix}')


def _print_presets() -> None:
    print('Preset          Size limit   Max height')
    for name, limits in PRESET_LIMITS.items():
        size = f"{limits['size_mb']} MB" if limits.get('size_mb') else '-'
        height = f"{limits['max_height']}p" if limits.get('max_height') else '-'
        print(f"{name.replace('_', ' '):<16}{size:<13}{height}")


# ---------------------------------------------------------------------------
# Asking and suggesting
# ---------------------------------------------------------------------------

def _ask(prompt: str) -> str | None:
    """A line of input, or None if there's nobody to answer."""
    if not _is_interactive():
        return None
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def _pick(options: list[str], prompt: str = 'Pick one') -> str | None:
    """Show numbered options; return the chosen one, or None."""
    for i, option in enumerate(options, 1):
        print(f"  {i}. {option}", file=sys.stderr)
    answer = _ask(f"{prompt} [1-{len(options)}, Enter to cancel]: ")
    if answer and answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1]
    return None


def _report_clarification(result: ClarificationError, request: str, verbose: bool) -> str | None:
    """Print a parse problem.  Returns a revised request if the user picked a way forward."""
    # With someone there to answer, a question is just a question.
    asking = bool(result.options) and _is_interactive()
    print(result.reason if asking else f"Error: {result.reason}", file=sys.stderr)
    if result.code and verbose:
        print(f"Code:  {result.code}", file=sys.stderr)

    if result.options:
        if _is_interactive():
            choice = _pick(result.options)
            if choice:
                return _apply_choice(request, result, choice)
            return None
        for opt in result.options:
            print(f"  - {opt}", file=sys.stderr)
        return None

    if result.code == 'unrecognized':
        guesses = suggest_commands(request)
        if guesses:
            print("Did you mean one of these?", file=sys.stderr)
            if _is_interactive():
                return _pick(guesses)
            for guess in guesses:
                print(f"  ffmpegi {guess} <file>", file=sys.stderr)
        print("See ffmpegi --examples for what I can do.", file=sys.stderr)
    return None


def _apply_choice(request: str, result: ClarificationError, choice: str) -> str:
    if not result.source:
        return choice
    pattern = re.compile(r'\b' + re.escape(result.source) + r'\b', re.IGNORECASE)
    if pattern.search(request):
        return pattern.sub(choice, request, count=1)
    normalized = normalize(request)
    if pattern.search(normalized):
        return pattern.sub(choice, normalized, count=1)
    return choice


def _resolve_missing_file(f: Path) -> Path | None:
    """A file that doesn't exist: suggest a close match, using it if the user agrees."""
    print(f"File not found: {f}", file=sys.stderr)
    folder = f.parent if str(f.parent) else Path('.')
    try:
        names = [c.name for c in folder.iterdir() if c.is_file()]
    except OSError:
        return None
    # Compare with and without the extension, so clip.mov finds clip.mp4 too.
    guess = suggest_word(f.name, names, cutoff=70)
    if guess is None:
        stems = {Path(n).stem: n for n in names}
        stem_guess = suggest_word(f.stem, list(stems), cutoff=70)
        guess = stems[stem_guess] if stem_guess else None
    if guess is None:
        return None
    candidate = folder / guess
    answer = _ask(f"Did you mean {candidate}? [Y/n] ")
    if answer is None:
        print(f"Did you mean {candidate}?", file=sys.stderr)
        return None
    return candidate if answer.lower() in ('', 'y', 'yes') else None


def _choose_output(plan_output: Path, explicit: bool, args: argparse.Namespace) -> Path | None:
    """Don't silently overwrite.  Auto-named files get a free name; one the user named is asked about."""
    if '%' in plan_output.name or not plan_output.exists() or args.yes or args.dry_run:
        return plan_output
    if not explicit:
        return unique_path(plan_output)
    answer = _ask(f"{plan_output} already exists. Overwrite? [y/N] ")
    if answer is None:
        print(f"Error: {plan_output} already exists. Use -y to overwrite.", file=sys.stderr)
        return None
    return plan_output if answer.lower() in ('y', 'yes') else None


# ---------------------------------------------------------------------------
# Running a plan
# ---------------------------------------------------------------------------

_BLACK_BARS_RE = re.compile(r'crop=(\d+):(\d+):(\d+):(\d+)')


def _detect_black_bars(path: Path, duration: float | None) -> tuple[int, int, int, int] | None:
    """Sample a stretch from the middle, where a title card won't fool it."""
    start = (duration or 0) * 0.4
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-ss', f'{start:.2f}', '-i', str(path), '-t', '20',
             '-vf', 'cropdetect=round=2', '-an', '-f', 'null', '-'],
            capture_output=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    matches = _BLACK_BARS_RE.findall(result.stderr.decode('utf-8', 'replace'))
    if not matches:
        return None
    w, h, x, y = (int(v) for v in matches[-1])
    return w, h, x, y


def _check_plan_against_media(plan: EditPlan, info: MediaInfo | None) -> str | None:
    """Things only knowable by looking at the file."""
    if info is None:
        return None
    name = info.path.name
    if plan.extract_audio and not info.has_audio:
        return f"{name} has no audio track to extract."
    if (plan.normalize_audio or plan.volume is not None or plan.volume_db is not None) and not info.has_audio:
        return f"{name} has no audio track to change."
    video_only_op = (
        plan.make_gif or plan.screenshot or plan.frames_every is not None or plan.crop_w or plan.crop_aspect
        or plan.target_resolution or plan.rotate or plan.flip_h or plan.flip_v or plan.grayscale or plan.fps
    )
    if video_only_op and not info.has_video:
        return f"{name} has no video to work on."
    if plan.subtitle_mode == 'extract' and not info.has_subs:
        return f"{name} has no subtitle track to extract."
    if info.duration:
        if plan.trim_start is not None and plan.trim_start >= info.duration:
            return f"{name} is only {info.duration:.1f}s long, so it can't start at {plan.trim_start:g}s."
        if plan.screenshot_at and plan.screenshot_at >= info.duration:
            return f"{name} is only {info.duration:.1f}s long, so there's no frame at {plan.screenshot_at:g}s."
    return None


def _prepare_plan(plan: EditPlan, info: MediaInfo | None, args: argparse.Namespace) -> None:
    """Fill in what needs a look at the file or the machine."""
    if plan.auto_crop and info is not None:
        bars = _detect_black_bars(info.path, info.duration)
        if bars:
            plan.crop_w, plan.crop_h, plan.crop_x, plan.crop_y = bars
            if info.width == bars[0] and info.height == bars[1]:
                plan.warnings.append("No black bars found, so the picture stays as it is.")
                plan.crop_w = plan.crop_h = plan.crop_x = plan.crop_y = None
        else:
            plan.warnings.append("Couldn't detect any black bars.")
    if plan.hw_accel == 'auto':
        plan.hw_accel = detect_gpu()
        if plan.hw_accel is None:
            plan.warnings.append("No working GPU encoder found, so this runs on the CPU.")


def _report_result(output: Path, started: float, args: argparse.Namespace, source: MediaInfo | None) -> None:
    if args.quiet:
        return
    elapsed = time.monotonic() - started
    pattern_dir = output.parent if '%' in output.name else None
    if pattern_dir is not None:
        made = sorted(pattern_dir.glob(re.sub(r'%\d*d', '*', output.name)))
        print(f"Done in {elapsed:.1f}s: {len(made)} files, {made[0] if made else output} ...", file=sys.stderr)
        return
    if not output.exists():
        print(f"Done in {elapsed:.1f}s: {output}", file=sys.stderr)
        return
    size = output.stat().st_size
    detail = format_size(size)
    if source and source.size_bytes and source.has_video and output.suffix.lower() not in IMAGE_EXTS:
        change = (size - source.size_bytes) / source.size_bytes * 100
        if abs(change) >= 1:
            detail += f", {abs(change):.0f}% {'smaller' if change < 0 else 'bigger'}"
    print(f"Done in {elapsed:.1f}s: {output} ({detail})", file=sys.stderr)


def _cleanup_passlogs(jobs: list) -> None:
    for job in jobs:
        if job.passlog:
            shutil.rmtree(Path(job.passlog).parent, ignore_errors=True)
        if job.temp_file:
            Path(job.temp_file).unlink(missing_ok=True)


def _run_jobs(jobs: list, args: argparse.Namespace, *, fallback_ok: bool) -> int:
    rc = 0
    try:
        for job in jobs:
            rc = run_ffmpeg(
                job.args, video_duration=job.duration, verbose=args.verbose,
                label=job.label, quiet=args.quiet, show_errors=not fallback_ok,
            )
            if rc != 0:
                break
    finally:
        _cleanup_passlogs(jobs)
    # FFmpeg's own codes are Windows error numbers like 3199971767: nothing a script can use.
    return rc if rc in (0, 130) else 1


def _execute(
    plan: EditPlan,
    output_path: Path,
    media: list | None,
    video_duration: float | None,
    args: argparse.Namespace,
    label: str = 'Encoding',
) -> int:
    source = media[0] if media else None
    started = time.monotonic()

    if '%' in output_path.name:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    jobs = build_jobs(plan, output_path, video_duration=video_duration, media=media, label=label)
    _say_warnings(args, plan)

    if args.dry_run or args.verbose:
        for job in jobs:
            print(_fmt_cmd(job.args))
    if args.dry_run:
        _cleanup_passlogs(jobs)
        return 0

    # A GPU encoder can be compiled in and still not work here, which the probe only
    # catches for 'auto'.  Named ones get one go, then the CPU.
    try:
        rc = _run_jobs(jobs, args, fallback_ok=bool(plan.hw_accel))
        if rc not in (0, 130) and plan.hw_accel:
            print(f"The {plan.hw_accel} encoder didn't work here. Trying again on the CPU...", file=sys.stderr)
            plan.hw_accel = None
            jobs = build_jobs(plan, output_path, video_duration=video_duration, media=media, label=label)
            rc = _run_jobs(jobs, args, fallback_ok=False)
    except PermissionError:
        print(f"Permission denied writing to: {output_path}", file=sys.stderr)
        return 1
    if rc != 0:
        return rc

    # A size target is a promise.  If the encoder overshot, go again with less to spend.
    target = size_target_mb(plan, video_duration, media)
    attempts = 0
    size_scale = 1.0
    while target is not None and output_path.exists() and attempts < 2:
        actual_mb = output_path.stat().st_size / (1024 ** 2)
        if actual_mb <= target:
            break
        attempts += 1
        # Size doesn't track bitrate one-to-one, so don't swing too far on one result.
        size_scale *= max(0.5, target / actual_mb * 0.97)
        _status(args, f"Came out at {actual_mb:.1f} MB, over the {target:g} MB target. Tightening and trying again...")
        jobs = build_jobs(
            plan, output_path, video_duration=video_duration, media=media,
            size_scale=size_scale, label=label,
        )
        rc = _run_jobs(jobs, args, fallback_ok=False)
        if rc != 0:
            return rc
    if target is not None and output_path.exists() and output_path.stat().st_size / (1024 ** 2) > target:
        print(f"Note: couldn't get it under {target:g} MB. Try lowering the resolution as well.", file=sys.stderr)

    _report_result(output_path, started, args, source)
    return 0


def _run_local(
    plan: EditPlan,
    ref: Path,
    args: argparse.Namespace,
    video_duration: float | None,
    media: list | None,
    explicit_output: Path | None,
    label: str = 'Encoding',
) -> int:
    info = media[0] if media else None
    problem = _check_plan_against_media(plan, info)
    if problem:
        print(f"Error: {problem}", file=sys.stderr)
        return 1

    if plan.split_parts and not (video_duration or (info and info.duration)):
        print("Error: I need to know the length to split into parts, and couldn't read it.", file=sys.stderr)
        return 1

    _prepare_plan(plan, info, args)

    derived = derive_output_path(plan, ref)
    if explicit_output is not None:
        output_path = explicit_output
    else:
        output_path = derived
    chosen = _choose_output(output_path, explicit_output is not None, args)
    if chosen is None:
        return 1
    output_path = chosen

    try:
        same_file = '%' not in output_path.name and output_path.resolve() in [Path(i).resolve() for i in plan.inputs]
    except OSError:
        same_file = False
    if same_file:
        print("Error: the output can't be the same file as the input.", file=sys.stderr)
        return 1

    if not args.dry_run:
        phrases = describe_plan(plan)
        if phrases:
            _status(args, f"{', '.join(phrases)} -> {output_path}")

    return _execute(plan, output_path, media, video_duration, args, label=label)


def _run_record(plan: EditPlan, args: argparse.Namespace) -> int:
    output_path = Path(args.output) if args.output else default_output_path()

    # Ask about audio, unless the request already said
    audio_device: str | None = None
    wants_audio = plan.record_audio
    if not plan.mute and not wants_audio and not args.dry_run:
        answer = _ask("Capture audio? [Y/n] ")
        wants_audio = answer is not None and answer.lower() in ('', 'y', 'yes')
    if wants_audio and not plan.mute:
        devices = list_audio_devices()
        if not devices:
            print("No audio input devices found — recording without audio.", file=sys.stderr)
        elif plan.record_audio or not _is_interactive():
            audio_device = devices[0]['name']
        else:
            print("Audio input devices:", file=sys.stderr)
            for d in devices:
                print(f"  {d['index']}. {d['name']}", file=sys.stderr)
            choice = _ask("Pick a device [0]: ") or ''
            idx = int(choice) if choice.isdigit() else 0
            matched = next((d for d in devices if d['index'] == idx), devices[0])
            audio_device = matched['name']

    record_args = build_record_args(
        output_path,
        audio_device,
        plan.record_duration,
        framerate=int(plan.fps) if plan.fps else 30,
    )
    if args.dry_run or args.verbose:
        print(_fmt_cmd(record_args))
    if args.dry_run:
        return 0
    _status(args, f"Recording to {output_path}  (Ctrl+C to stop)")
    started = time.monotonic()
    rc = run_ffmpeg(
        record_args, video_duration=plan.record_duration, verbose=args.verbose,
        label='Recording', quiet=args.quiet, recording=True,
    )
    if rc == 0:
        _report_result(output_path, started, args, None)
    return rc


def _run_download(plan: EditPlan, args: argparse.Namespace, video_duration: float | None) -> int:
    output_dir = Path(args.output).parent if args.output else Path.cwd()
    needs_ffmpeg_before = _has_post_download_ffmpeg_ops(plan)
    template = None
    if args.output and not needs_ffmpeg_before:
        out = Path(args.output)
        template = str(out.with_suffix('')) + '.%(ext)s'
    ytdlp_args = build_ytdlp_args(plan, output_dir, output_template=template)

    # Check for remaining ffmpeg ops (trim already consumed by ytdlp_args)
    needs_ffmpeg = _has_post_download_ffmpeg_ops(plan)

    if args.dry_run or args.verbose:
        print(_fmt_cmd(ytdlp_args))
    if needs_ffmpeg and (args.dry_run or args.verbose):
        print("  -> then ffmpeg on <downloaded file> (command shown after download)")

    if args.dry_run:
        return 0

    rc, captured = run_ytdlp(ytdlp_args, quiet=args.quiet)
    if rc != 0:
        return rc

    # Validate the captured filepath(s): a playlist prints one per video
    lines = [ln.strip() for ln in captured.splitlines() if ln.strip()]
    downloaded = [Path(ln) for ln in lines if _exists(Path(ln))]
    if not downloaded:
        print("Error: couldn't determine downloaded file path.", file=sys.stderr)
        return 1

    if not needs_ffmpeg:
        for path in downloaded:
            _status(args, f"Saved {path} ({format_size(path.stat().st_size)})")
        return 0

    worst = 0
    for path in downloaded:
        # Wire the downloaded file as the ffmpeg input
        plan_for_file = dataclasses.replace(plan, inputs=[path], warnings=[], corrections=[])
        info = probe(path)
        duration = info.duration if info else None
        if plan.target_filesize_mb is not None and duration is None:
            try:
                duration = get_video_duration(path)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        explicit = Path(args.output) if args.output and len(downloaded) == 1 else None
        rc = _run_local(plan_for_file, path, args, duration, [info] if info else None, explicit)
        if rc != 0:
            worst = rc
    return worst


def _run_batch(
    request: str,
    files: list[Path],
    side_files: list[Path],
    args: argparse.Namespace,
) -> int:
    """The same edit on each of several files."""
    output_dir: Path | None = None
    if args.output:
        output_dir = Path(args.output)
        if output_dir.suffix:
            print("Error: with several files, -o has to be a folder.", file=sys.stderr)
            return 1
        if not args.dry_run:
            output_dir.mkdir(parents=True, exist_ok=True)

    failures: list[Path] = []
    announced = False
    total = len(files)
    for index, path in enumerate(files, 1):
        info = probe(path)
        result = parse(
            request,
            files=[path] + side_files,
            video_duration=info.duration if info else None,
            autocorrect=not args.strict,
        )
        if isinstance(result, ClarificationError):
            print(f"{path.name}: {result.reason}", file=sys.stderr)
            failures.append(path)
            continue
        if not announced:
            _say_corrections(args, result)
            announced = True
        _status(args, f"[{index}/{total}] {path.name}")
        explicit = None
        if output_dir is not None:
            explicit = output_dir / derive_output_path(result, path).name
        rc = _run_local(
            result, path, args, info.duration if info else None, [info] if info else None,
            explicit, label=f'{index}/{total}',
        )
        if rc == 130:
            return rc
        if rc != 0:
            failures.append(path)

    if total > 1 and not args.quiet:
        print(f"Finished {total - len(failures)} of {total} files.", file=sys.stderr)
    if failures:
        print("Failed: " + ', '.join(f.name for f in failures), file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    # Filenames and arrows shouldn't be able to crash us on a cp1252 console.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(errors='replace')
            except (ValueError, OSError):
                pass

    raw = sys.argv[1:] if argv is None else list(argv)
    # "-3db" is a volume, not a flag.
    raw = [_NEGATIVE_DB_RE.sub(r'minus \1', tok) for tok in raw]

    arg_parser = _build_arg_parser()
    # Intermixed: a flag can sit anywhere in the sentence, "make it 720p -n clip.mp4".
    args = arg_parser.parse_intermixed_args(raw)

    if args.examples:
        _print_examples()
        return 0
    if args.presets:
        _print_presets()
        return 0

    tokens = _join_spaced_filenames(args.tokens)
    urls = [_full_url(t) for t in tokens if _is_url(t)]
    if len(urls) > 1:
        # Each URL gets its own run, with its own output and any post-processing.
        base = [t for t in tokens if not _is_url(t)]
        if args.output:
            print("Error: -o can't name one file for several URLs.", file=sys.stderr)
            return 1
        worst = 0
        for url in urls:
            rc = main(_flags_from(args) + base + [url])
            if rc == 130:
                return rc
            if rc != 0:
                worst = rc
        return worst

    tokens, named_output = _take_output_name(tokens)
    if named_output and not args.output:
        args.output = named_output

    request, input_files, url = split_request_and_files(tokens)
    input_files = _expand_inputs(input_files)

    if not request.strip():
        if input_files:
            print("Tell me what to do with it, for example: ffmpegi compress for discord "
                  f"{input_files[0]}", file=sys.stderr)
            print("Or see what's inside: ffmpegi info " + str(input_files[0]), file=sys.stderr)
        else:
            arg_parser.print_help()
        return 1

    # Warn and discard local files when a URL is present
    if url and input_files:
        print(
            f"Warning: ignoring input file(s) {[str(f) for f in input_files]} "
            f"— using URL instead.",
            file=sys.stderr,
        )
        input_files = []

    # Screen-record commands have no input file — skip the CWD fallback.
    first_look = parse(request, video_duration=None, autocorrect=not args.strict)
    is_record = isinstance(first_look, EditPlan) and first_look.record_screen

    # CWD fallback (local-file mode only)
    if not url and not input_files and not is_record:
        unparseable = isinstance(first_look, ClarificationError) and first_look.code != 'no_input_file'
        if not unparseable:
            cwd = _cwd_media_files()
            if len(cwd) == 1:
                input_files = cwd
            else:
                msg = (
                    "Multiple media files in the current directory — "
                    "pass the one you want as the last argument."
                    if cwd else
                    "No input file specified — pass one as the last argument."
                )
                print(f"Error: {msg}", file=sys.stderr)
                return 1

    # Verify every collected local file exists (not needed for record)
    checked: list[Path] = []
    for f in input_files:
        if _exists(f):
            checked.append(f)
            continue
        replacement = _resolve_missing_file(f)
        if replacement is None:
            return 1
        checked.append(replacement)
    input_files = checked

    # Check ffmpeg/ffprobe
    try:
        check_ffmpeg()
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 1

    # Check yt-dlp only when needed
    if url:
        try:
            check_ytdlp()
        except SystemExit as exc:
            print(str(exc), file=sys.stderr)
            return 1

    # Relative times ("last 30 seconds"), bitrates and the progress bar all need the length.
    infos: dict[Path, MediaInfo | None] = {f: probe(f) for f in input_files} if not url else {}
    primary = next(
        (f for f in input_files if f.suffix.lower() not in SUBTITLE_EXTS | IMAGE_EXTS), None
    ) if input_files else None
    video_duration: float | None = None
    if primary is not None and infos.get(primary):
        video_duration = infos[primary].duration

    # Parse, and let the user answer any question that comes back
    result = None
    for _ in range(4):
        result = parse(
            request,
            files=input_files if input_files else None,
            video_duration=video_duration,
            url=url,
            autocorrect=not args.strict,
        )
        if not isinstance(result, ClarificationError):
            break
        revised = _report_clarification(result, request, args.verbose)
        if revised is None:
            return 1
        request = revised
    if isinstance(result, ClarificationError):
        return 1

    plan: EditPlan = result
    _say_corrections(args, plan)

    if args.explain:
        _print_plan(plan)
        phrases = describe_plan(plan)
        if phrases:
            print("Plan: " + ', '.join(phrases))

    # ------------------------------------------------------------------ #
    # Info                                                                 #
    # ------------------------------------------------------------------ #
    if plan.show_info:
        shown = 0
        for f in input_files:
            info = infos.get(f)
            if info is None:
                print(f"{f}: couldn't read this as media.", file=sys.stderr)
                continue
            print(describe_media(info))
            shown += 1
        return 0 if shown else 1

    # ------------------------------------------------------------------ #
    # Screen-record path                                                   #
    # ------------------------------------------------------------------ #
    if plan.record_screen:
        _say_warnings(args, plan)
        return _run_record(plan, args)

    # ------------------------------------------------------------------ #
    # Download path                                                        #
    # ------------------------------------------------------------------ #
    if plan.download_url:
        _say_warnings(args, plan)
        return _run_download(plan, args, video_duration)

    # ------------------------------------------------------------------ #
    # Local-file ffmpeg path                                               #
    # ------------------------------------------------------------------ #
    if not plan.inputs:
        print("Error: No input file specified.", file=sys.stderr)
        return 1

    side_files = [f for f in (plan.subtitle_file, plan.watermark_file, plan.audio_file) if f]
    main_files = [f for f in input_files if f not in side_files]

    # Several inputs and no merge: the same edit on each.
    if len(plan.inputs) == 1 and len(main_files) > 1:
        return _run_batch(request, main_files, side_files, args)

    media = [infos.get(f) for f in plan.inputs]
    if not any(media):
        media = None
    ref = plan.inputs[0]
    # "input" for a merge's total length is every clip's, handled by output_duration
    return _run_local(
        plan, ref, args, video_duration if len(plan.inputs) == 1 else None, media,
        Path(args.output) if args.output else None,
    )


def _flags_from(args: argparse.Namespace) -> list[str]:
    flags = []
    for attr, flag in (
        ('dry_run', '-n'), ('yes', '-y'), ('quiet', '-q'), ('explain', '--explain'),
        ('verbose', '-v'), ('strict', '--strict'),
    ):
        if getattr(args, attr):
            flags.append(flag)
    return flags


if __name__ == '__main__':
    sys.exit(main())
