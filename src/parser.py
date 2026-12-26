from __future__ import annotations
import dataclasses
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent))

from vocabulary import (
    TRIM_VERBS, CONVERT_VERBS, RESIZE_VERBS, COMPRESS_VERBS,
    EXTRACT_AUDIO_VERBS, MERGE_VERBS, DOWNLOAD_INTENT_VERBS,
    RESOLUTION_SYNONYMS, FORMAT_ALIASES, PRESET_TRIGGERS,
    RANGE_PATTERNS, DURATION_PATTERNS, RELATIVE_TIME_PATTERNS,
    FILESIZE_PATTERNS, UNIT_TO_BYTES, SEQUENCERS, NUMBER_WORDS,
    QUALITY_KEYWORDS, SUB_KEYWORDS, SUB_AUTO_KEYWORDS,
    PLAYLIST_KEYWORDS, THUMBNAIL_KEYWORDS, METADATA_KEYWORDS,
    SUB_LANG_RE, SUB_LANG_MAP, CUT_AT_PATTERN,
    RECORD_VERBS, CROP_VERBS,
    DIMENSIONS_PATTERN, DIMENSIONS_BY_PATTERN,
    SCALE_PCT_PATTERN, SCALE_MULT_PATTERN, SCALE_WORDS,
    CROP_ASPECT_MAP, CROP_POSITION_MAP, KNOWN_UNSUPPORTED,
    VIDEO_EXTS, AUDIO_EXTS, IMAGE_EXTS, SUBTITLE_EXTS,
)
from models import EditPlan, ClarificationError
from normalize import normalize
from operations import extract_operations, extract_text_overlay
from spelling import correct_spelling
from timeparse import (
    _parse_timestamp, _parse_time_expr, _UNIT_TO_SECS, fmt_time as _fmt_time,
)


# ---------------------------------------------------------------------------
# Parameter extraction helpers
# ---------------------------------------------------------------------------

# A bare "720" is a resolution, but not in "720 seconds", "720 mb" or "720 wide".
_NOT_RESOLUTION_AFTER = (
    r'(?!\s*(?:s|sec|secs|seconds?|m|min|mins|minutes?|h|hrs?|hours?|mb|gb|kb|'
    r'megabytes?|gigabytes?|kilobytes?|megs?|gigs?|%|percent|x|fps|hz|degrees?|wide|'
    r'pixels?\s+wide|by|times|k)\b)'
)


def _extract_resolution(text: str, allow_bare: bool = True) -> str | None:
    """Return canonical resolution string ('720p', '1080p', etc.) or None.

    allow_bare=False ignores plain numbers, for segments where a number is a time.
    """
    text_lower = text.lower()
    # Build a flat list of (synonym, canonical) sorted by synonym length descending
    # so longer (more specific) synonyms are matched before shorter ones.
    candidates: list[tuple[str, str]] = []
    for canonical, synonyms in RESOLUTION_SYNONYMS.items():
        for syn in synonyms:
            candidates.append((syn.lower(), canonical))
    candidates.sort(key=lambda x: len(x[0]), reverse=True)
    for syn, canonical in candidates:
        if syn.isdigit():
            if not allow_bare:
                continue
            pattern = r'(?<![\d:.])' + syn + r'\b' + _NOT_RESOLUTION_AFTER
        else:
            pattern = r'\b' + re.escape(syn) + r'\b'
        if re.search(pattern, text_lower):
            return canonical
    return None


def _extract_format(text: str) -> str | None:
    """Return canonical format string ('mp4', 'mkv', etc.) or None."""
    text_lower = text.lower()
    for canonical, aliases in FORMAT_ALIASES.items():
        for alias in aliases:
            if re.search(r'\b' + re.escape(alias.lower()) + r'\b', text_lower):
                return canonical
    return None


def _extract_preset(text: str) -> str | None:
    """Return preset key ('discord', 'twitter', etc.) or None.

    "from twitter" names where a download comes from, not where it's going.
    """
    text_lower = text.lower()
    for preset, triggers in PRESET_TRIGGERS.items():
        for trigger in triggers:
            if re.search(r'(?<!from )\b' + re.escape(trigger.lower()) + r'\b', text_lower):
                return preset
    return None


# Audio format keys that are audio-only (used when extracting audio)
_AUDIO_FORMATS = {'mp3', 'wav', 'm4a', 'aac', 'flac', 'ogg', 'opus', 'wma', 'aiff', 'ac3'}

def _extract_audio(text: str) -> tuple[bool, str | None]:
    """Return (extract_audio, audio_format_or_None)."""
    from rapidfuzz import process, fuzz
    result = process.extractOne(text, EXTRACT_AUDIO_VERBS, scorer=fuzz.partial_ratio)
    if not result or result[1] < 80:
        return False, None
    fmt = _extract_format(text)
    if fmt not in _AUDIO_FORMATS:
        fmt = None
    return True, fmt


def _extract_filesize(text: str) -> float | None:
    """Return filesize target in MB, or None."""
    for pat in FILESIZE_PATTERNS:
        m = pat.search(text)
        if m:
            bytes_per_unit = UNIT_TO_BYTES.get(m.group('unit').lower().strip())
            if bytes_per_unit is None:  # "max 5 minutes": a number, but not a size
                continue
            return (float(m.group('n')) * bytes_per_unit) / (1024 ** 2)
    return None


_WIDTH_RE = re.compile(
    r'\b(?P<n>\d{2,5})\s*(?:px\s+|pixels?\s+)?wide\b|\bwidth\s+(?:of\s+|to\s+)?(?P<n2>\d{2,5})\b',
    re.IGNORECASE,
)
_HEIGHT_RE = re.compile(
    r'\b(?P<n>\d{2,5})\s*(?:px\s+|pixels?\s+)?(?:tall|high)\b|\bheight\s+(?:of\s+|to\s+)?(?P<n2>\d{2,5})\b',
    re.IGNORECASE,
)


def _extract_resize(text: str) -> dict:
    """Return any of {target_width, target_height, target_scale_pct} found in text."""
    fields: dict = {}

    # WxH or W by H
    for pat in (DIMENSIONS_PATTERN, DIMENSIONS_BY_PATTERN):
        m = pat.search(text)
        if m:
            fields['target_width'] = int(m.group('w'))
            fields['target_height'] = int(m.group('h'))
            return fields

    # "1280 wide", "width 1280", "720 tall", "height of 720"
    m = _WIDTH_RE.search(text)
    if m:
        fields['target_width'] = int(m.group('n') or m.group('n2'))
        return fields
    m = _HEIGHT_RE.search(text)
    if m:
        fields['target_height'] = int(m.group('n') or m.group('n2'))
        return fields

    # Percentage
    m = SCALE_PCT_PATTERN.search(text)
    if m:
        fields['target_scale_pct'] = float(m.group('pct'))
        return fields

    # Multiplier (e.g. 2x, 0.5x)
    m = SCALE_MULT_PATTERN.search(text)
    if m:
        fields['target_scale_pct'] = float(m.group('mult')) * 100.0
        return fields

    # Word-based (half the size, double the resolution, make it half…)
    for word, pct in SCALE_WORDS.items():
        if re.search(
            r'\b' + word + r'\s+(?:the\s+|its\s+)?(?:size|resolution|res|dimensions)\b'
            r'|\bmake\s+(?:it\s+)?' + word + r'\b(?!\s+(?:speed|as\s+fast|volume))',
            text, re.IGNORECASE,
        ):
            fields['target_scale_pct'] = pct
            return fields

    return fields


_CROP_VERB_RE = re.compile(
    r'\b(?:crop|crops|cropped|cropping|crop\s+to|crop\s+out|trim\s+frame|cut\s+frame'
    r'|remove\s+black\s+bars?|letterbox\s+crop|zoom\s+crop)\b',
    re.IGNORECASE,
)


def _extract_crop(text: str) -> dict:
    """Return crop_* fields found in text, or empty dict.

    Aspect ratios are always treated as crop targets.
    WxH dimensions only become a crop when an explicit crop verb is present;
    otherwise they are resize targets handled by _extract_resize.
    """
    text_l = text.lower()

    # Aspect ratio — always implies spatial crop (not a resize).  The guards stop
    # "2:1" matching inside a timestamp such as "12:10".
    for phrase, canonical in sorted(CROP_ASPECT_MAP.items(), key=lambda x: -len(x[0])):
        if re.search(r'(?<![\w:./])' + re.escape(phrase) + r'(?![\w:./])', text_l):
            return {'crop_aspect': canonical}

    # WxH — only crop when "crop" verb is explicitly present
    if _CROP_VERB_RE.search(text):
        m = DIMENSIONS_PATTERN.search(text) or DIMENSIONS_BY_PATTERN.search(text)
        if m:
            result: dict = {'crop_w': int(m.group('w')), 'crop_h': int(m.group('h'))}
            for phrase in sorted(CROP_POSITION_MAP, key=len, reverse=True):
                if re.search(r'\b' + re.escape(phrase) + r'\b', text_l):
                    result['crop_anchor'] = phrase.replace('-', ' ').replace('middle', 'center')
                    break
            return result

    return {}


# ---------------------------------------------------------------------------
# Span masking and sequencer splitting
# ---------------------------------------------------------------------------

def _find_param_spans(text: str) -> list[tuple[int, int]]:
    """Return (start, end) spans of all pattern matches in text.

    Used to prevent sequencer splitting inside parameter expressions
    like 'from 1:30 to 2:45' or 'under 25 mb'.
    """
    spans: list[tuple[int, int]] = []
    all_patterns = list(RANGE_PATTERNS) + list(DURATION_PATTERNS) + list(FILESIZE_PATTERNS)
    for pat in all_patterns:
        for m in pat.finditer(text):
            spans.append((m.start(), m.end()))
    for rtp in RELATIVE_TIME_PATTERNS:
        for m in rtp['pattern'].finditer(text):
            spans.append((m.start(), m.end()))
    return spans


def _in_any_span(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(s <= pos < e for s, e in spans)


def _split_on_sequencers(text: str, param_spans: list[tuple[int, int]]) -> list[str]:
    """Split text on SEQUENCERS that do not fall inside a param span."""
    sorted_seqs = sorted(SEQUENCERS, key=len, reverse=True)
    seq_re = re.compile(
        r'\b(?:' + '|'.join(re.escape(s) for s in sorted_seqs) + r')\b',
        re.IGNORECASE,
    )
    split_points: list[tuple[int, int]] = []
    for m in seq_re.finditer(text):
        if not _in_any_span(m.start(), param_spans):
            split_points.append((m.start(), m.end()))

    if not split_points:
        return [text.strip()] if text.strip() else []

    segments: list[str] = []
    prev = 0
    for start, end in split_points:
        seg = text[prev:start].strip()
        if seg:
            segments.append(seg)
        prev = end
    tail = text[prev:].strip()
    if tail:
        segments.append(tail)
    return segments if segments else [text.strip()]


# ---------------------------------------------------------------------------
# Verb detection
# ---------------------------------------------------------------------------

_RECORD_TIME_RE = re.compile(
    r'\b\d+(?:\.\d+)?\s*(?:s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?)\b', re.IGNORECASE
)

_INTENT_VERB_LISTS: list[tuple[str, list[str]]] = [
    ('trim',          list(TRIM_VERBS)),
    ('convert',       list(CONVERT_VERBS)),
    ('resize',        list(RESIZE_VERBS)),
    ('compress',      list(COMPRESS_VERBS)),
    ('extract_audio', list(EXTRACT_AUDIO_VERBS)),
    ('merge',         list(MERGE_VERBS)),
    ('download',      list(DOWNLOAD_INTENT_VERBS)),
    ('record',        list(RECORD_VERBS)),
    ('crop',          list(CROP_VERBS)),
]

_INTENT_PRIORITY = {
    'trim': 6, 'convert': 5, 'resize': 4,
    'compress': 3, 'extract_audio': 2, 'merge': 1, 'download': 7,
    'record': 8, 'crop': 4,
}


def _detect_intent(segment: str) -> str | None:
    """Detect the primary edit intent for a text segment using rapidfuzz.

    Position heuristic: prefer verb matches at the start of the segment
    (first three words) over matches found anywhere. Best-effort — may
    misfire on edge cases where a verb word appears mid-sentence as a noun.
    """
    from rapidfuzz import process, fuzz

    THRESHOLD = 80
    words = segment.split()
    prefix = ' '.join(words[:3])

    best_intent: str | None = None
    best_score = 0
    best_match_len = 0  # length of matched verb string; longer = more specific

    for intent, verbs in _INTENT_VERB_LISTS:
        # Check prefix first for position bonus
        prefix_result = process.extractOne(prefix, verbs, scorer=fuzz.partial_ratio)
        full_result = process.extractOne(segment, verbs, scorer=fuzz.partial_ratio)

        score = 0
        matched_verb = ''
        if prefix_result and prefix_result[1] >= THRESHOLD:
            score = prefix_result[1] + 5  # position bonus
            matched_verb = prefix_result[0]
        elif full_result and full_result[1] >= THRESHOLD:
            score = full_result[1]
            matched_verb = full_result[0]

        # Exact whole-word match bonus: when the matched verb appears as a
        # complete word (not a substring of a different word) in the segment,
        # add +10 to break ties that arise from partial_ratio matching substrings.
        # Example: 'clip' scores 100 against 'glue these clips' via partial_ratio
        # because 'clip' is a substring of 'clips', but it is NOT a whole word.
        if matched_verb and re.search(
            r'\b' + re.escape(matched_verb.lower()) + r'\b',
            segment.lower(),
        ):
            score += 10

        match_len = len(matched_verb)

        # Prefer: higher score, then longer matched verb (more specific), then priority order
        if (
            score > best_score
            or (score == best_score and match_len > best_match_len)
            or (
                score == best_score
                and match_len == best_match_len
                and best_intent is not None
                and _INTENT_PRIORITY.get(intent, 0) > _INTENT_PRIORITY.get(best_intent, 0)
            )
        ):
            best_score = score
            best_intent = intent
            best_match_len = match_len

    return best_intent if best_score >= THRESHOLD else None


# ---------------------------------------------------------------------------
# Word-number → digit replacement for time context
# ---------------------------------------------------------------------------

# Precompile compound (tens + ones) and single-word number patterns used before time units.
_TENS_WORDS = {'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety'}
_ONES_WORDS = {
    'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine',
    'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen',
    'seventeen', 'eighteen', 'nineteen',
}
_TENS_ALT = '|'.join(_TENS_WORDS)
_ONES_ALT = '|'.join(_ONES_WORDS)
_COMPOUND_NUM_RE = re.compile(
    r'\b(?P<tens>' + _TENS_ALT + r')\s+(?P<ones>' + _ONES_ALT + r')\b'
    r'(?=\s+(?:seconds?|minutes?|hours?)\b)',
    re.IGNORECASE,
)
_SINGLE_NUM_KEYS = sorted(
    [k for k in NUMBER_WORDS if NUMBER_WORDS[k] >= 1 and ' ' not in k and k not in ('a', 'an')],
    key=len, reverse=True,
)
_SINGLE_NUM_RE = re.compile(
    r'\b(?P<numword>' + '|'.join(re.escape(k) for k in _SINGLE_NUM_KEYS) + r')\b'
    r'(?=\s+(?:seconds?|minutes?|hours?)\b)',
    re.IGNORECASE,
)


def _replace_word_numbers(text: str) -> str:
    """Replace word-number expressions immediately before time units with digits.

    Examples:
      'first thirty seconds' -> 'first 30 seconds'
      'for forty five seconds' -> 'for 45 seconds'
      'to sixty seconds' -> 'to 60 seconds'
    """
    def _compound_repl(m: re.Match) -> str:
        key = m.group('tens').lower() + '-' + m.group('ones').lower()
        val = NUMBER_WORDS.get(key)
        return str(val) if val else m.group(0)

    def _single_repl(m: re.Match) -> str:
        key = m.group('numword').lower()
        val = NUMBER_WORDS.get(key)
        return str(val) if val else m.group(0)

    text = _COMPOUND_NUM_RE.sub(_compound_repl, text)
    text = _SINGLE_NUM_RE.sub(_single_repl, text)
    return text


# ---------------------------------------------------------------------------
# Trim extraction
# ---------------------------------------------------------------------------

# Matches "from {start} for {duration}" — start + duration semantics.
# Must be checked before RANGE_PATTERNS, which require "to" and would miss this form.
_UNIT_ALT = r'(?:s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?)'
_FROM_FOR_PATTERN = re.compile(
    r'(?:from|at|start(?:ing)?\s+(?:at|from))\s+(?P<start>[0-9:.]+(?:\s*' + _UNIT_ALT + r')?)'
    r'\s+for\s+(?P<dur>[0-9.]+\s*' + _UNIT_ALT + r')',
    re.IGNORECASE,
)
# "10 seconds from 1:30", "30 seconds starting at 1:00"
_DUR_FROM_PATTERN = re.compile(
    r'(?P<dur>[0-9.]+\s*' + _UNIT_ALT + r')\s+(?:from|start(?:ing)?\s+(?:at|from)|beginning\s+at)'
    r'\s+(?P<start>[0-9:.]+(?:\s*' + _UNIT_ALT + r')?)',
    re.IGNORECASE,
)
# A time on its own, and not a number that belongs to something else ("720p", "25 mb", "2x").
_T = (
    r'(?P<t>\d+:\d+(?::\d+)?(?:\.\d+)?|\d+(?:\.\d+)?(?:\s*' + _UNIT_ALT + r'\b)?)'
    r'(?!\s*(?:p\b|x\b|%|percent|k\b|fps|hz|degrees?|times|kilobytes?|megabytes?|gigabytes?|[kmg]b\b|megs?\b|gigs?\b|\d))'
)
_START_ONLY_PATTERNS = [
    re.compile(r'\b(?:start(?:ing)?(?:\s+(?:it|this))?(?:\s+at|\s+from)|begin(?:ning)?\s+at|skip\s+(?:ahead\s+)?to|jump\s+to)\s+' + _T, re.IGNORECASE),
    re.compile(r'\bfrom\s+' + _T + r'(?!\s+(?:to|into)\b)(?:\s+(?:on|onwards?|forward))?', re.IGNORECASE),
    re.compile(r'\b' + _T + r'\s+(?:onwards?|on\b|forward)', re.IGNORECASE),
    re.compile(r'\bafter\s+' + _T, re.IGNORECASE),
]
_END_ONLY_PATTERNS = [
    re.compile(r'\b(?:until|till|til|up\s+to|up\s+until|stop(?:ping)?\s+at|end(?:ing)?\s+at|finish(?:ing)?\s+at)\s+' + _T, re.IGNORECASE),
    re.compile(r'\b(?:trim|cut|shorten|clip|keep|chop|snip)(?:\s+(?:it|this|the\s+video))?(?:\s+down)?\s+to\s+(?:the\s+)?(?:first\s+)?' + _T, re.IGNORECASE),
    re.compile(r'\b' + _T + r'\s+long\b', re.IGNORECASE),
    re.compile(r'\b(?:make\s+it\s+)?(?:only\s+)?(?:the\s+)?first\s+' + _T, re.IGNORECASE),
]
_RANGE_START_WORD_RE = re.compile(r'(?:^|\s)(?:the\s+)?(?:start|beginning|top)$', re.IGNORECASE)
_RANGE_END_WORD_RE = re.compile(r'^(?:the\s+)?(?:end|finish)\b', re.IGNORECASE)
_RANGE_TIME_TAIL_RE = re.compile(
    r'(?:^|\s)(?P<t>\d+:\d+(?::\d+)?(?:\.\d+)?|\d+(?:\.\d+)?(?:\s*' + _UNIT_ALT + r')?)$', re.IGNORECASE
)
_RANGE_TIME_HEAD_RE = re.compile(
    r'^(?P<t>\d+:\d+(?::\d+)?(?:\.\d+)?|\d+(?:\.\d+)?(?:\s*' + _UNIT_ALT + r')?)(?![\w:.%])', re.IGNORECASE
)
_RES_NUMBERS = {'144', '240', '360', '480', '720', '1080', '1440', '2160', '4320'}


def _range_bounds(start: str, end: str) -> tuple[float, float | None] | None:
    """Read the two sides of a 'from X to Y' match.  None when they aren't times:
    the loose patterns also catch "from avi to mp4" and "from 1080 to 720"."""
    start, end = start.strip(), end.strip()
    if _RANGE_START_WORD_RE.search(start):
        s_val = 0.0
    else:
        m = _RANGE_TIME_TAIL_RE.search(start)
        if not m:
            return None
        s_val = _parse_time_expr(m.group('t'))
    if _RANGE_END_WORD_RE.match(end):
        return s_val, None
    m = _RANGE_TIME_HEAD_RE.match(end)
    if not m:
        return None
    if start in _RES_NUMBERS and m.group('t') in _RES_NUMBERS and float(start) > float(m.group('t')):
        return None
    return s_val, _parse_time_expr(m.group('t'))


def _extract_trim(
    segment: str, video_duration: float | None
) -> dict[str, float] | ClarificationError:
    """Extract trim_start and trim_end from a text segment.

    Returns a dict with 'trim_start'/'trim_end' keys (possibly empty),
    or ClarificationError when duration is required but not supplied.

    Priority: RANGE_PATTERNS > RELATIVE_TIME_PATTERNS > DURATION_PATTERNS
    """
    # Pre-process: replace word-number expressions before time units
    # e.g. 'first thirty seconds' -> 'first 30 seconds'
    seg = _replace_word_numbers(segment)

    # 0. "from X for Y" — start + duration (checked before RANGE_PATTERNS which need "to")
    for pat in (_FROM_FOR_PATTERN, _DUR_FROM_PATTERN):
        m = pat.search(seg)
        if m:
            try:
                start = _parse_time_expr(m.group('start').strip())
                dur = _parse_time_expr(m.group('dur').strip())
                return {'trim_start': start, 'trim_end': start + dur}
            except Exception:
                pass

    # 1. Range patterns: "from X to Y", "X-Y", "between X and Y", etc.
    # Multiple patterns can match the same underlying span (e.g. "keep from X to Y" matches
    # both the keep-pattern and the from-pattern). Deduplicate by span overlap before counting.
    range_matches: list[tuple[float, float | None]] = []
    seen_spans: list[tuple[int, int]] = []
    for pat in RANGE_PATTERNS:
        for m in pat.finditer(seg):
            # Skip if this match overlaps an already-recorded span (same range, different pattern)
            if any(max(m.start(), s) < min(m.end(), e) for s, e in seen_spans):
                continue
            try:
                bounds = _range_bounds(m.group('start'), m.group('end'))
            except Exception:
                continue
            if bounds is None:
                continue
            range_matches.append(bounds)
            seen_spans.append((m.start(), m.end()))
    if len(range_matches) > 1:
        return ClarificationError(
            reason="Multiple time ranges in one trim aren't supported. Process them as separate clips.",
            code='multi_range_unsupported',
        )
    if len(range_matches) == 1:
        s_val, e_val = range_matches[0]
        if e_val is None:
            return {'trim_start': s_val}
        return {'trim_start': s_val, 'trim_end': e_val}

    # 2. Relative time patterns: first/last/middle/skip_first/etc.
    for rtp in RELATIVE_TIME_PATTERNS:
        m = rtp['pattern'].search(seg)
        if not m:
            continue
        kind = rtp['kind']
        try:
            n = float(m.group('n'))
        except (ValueError, TypeError):
            n = 0.0  # timestamp form — individual handlers re-parse via _parse_time_expr
        unit = m.group('unit').lower() if 'unit' in m.groupdict() and m.group('unit') else 's'
        dur_secs = n * _UNIT_TO_SECS.get(unit, 1)

        # --- single-point directional cut kinds ---
        if kind in ('cut_before', 'keep_after'):
            n_val = m.group('n')
            t = _parse_time_expr(n_val + ' ' + unit if ':' not in n_val else n_val)
            if video_duration is not None:
                return {'trim_start': t, 'trim_end': video_duration}
            return {'trim_start': t}
        if kind in ('cut_after', 'keep_before'):
            n_val = m.group('n')
            t = _parse_time_expr(n_val + ' ' + unit if ':' not in n_val else n_val)
            return {'trim_start': 0.0, 'trim_end': t}
        if kind == 'cut_first_2':
            if video_duration is not None:
                return {'trim_start': dur_secs, 'trim_end': video_duration}
            return {'trim_start': dur_secs}
        if kind == 'cut_last_2':
            if video_duration is None:
                return ClarificationError(
                    reason="I need the video's duration to resolve that.",
                    code='need_duration',
                )
            return {'trim_start': 0.0, 'trim_end': video_duration - dur_secs}
        # --- end single-point kinds ---
        if kind == 'first':
            return {'trim_start': 0.0, 'trim_end': dur_secs}
        if kind in ('last', 'keep_last'):
            if video_duration is None:
                return ClarificationError(
                    reason=f"I need the video's duration to resolve 'last {n} {unit}'.",
                    code='need_duration',
                )
            return {'trim_start': max(0.0, video_duration - dur_secs), 'trim_end': video_duration}
        if kind in ('skip_first', 'skip_first_2', 'cut_first'):
            if video_duration is None:
                return ClarificationError(
                    reason="I need the video's duration to resolve that.",
                    code='need_duration',
                )
            return {'trim_start': dur_secs, 'trim_end': video_duration}
        if kind in ('skip_last', 'skip_last_2', 'cut_last'):
            if video_duration is None:
                return ClarificationError(
                    reason="I need the video's duration to resolve that.",
                    code='need_duration',
                )
            return {'trim_start': 0.0, 'trim_end': video_duration - dur_secs}
        if kind == 'keep_first':
            return {'trim_start': 0.0, 'trim_end': dur_secs}
        if kind == 'middle':
            if video_duration is None:
                return ClarificationError(
                    reason="I need the video's duration to resolve 'middle N seconds'.",
                    code='need_duration',
                )
            centre = video_duration / 2
            return {'trim_start': max(0.0, centre - dur_secs / 2), 'trim_end': min(video_duration, centre + dur_secs / 2)}
        if kind in ('after', 'starting_after'):
            n_val = m.group('n')
            t = _parse_time_expr(n_val + ' ' + unit if ':' not in n_val else n_val)
            end = video_duration if video_duration is not None else t + dur_secs
            return {'trim_start': t, 'trim_end': end}
        if kind in ('before', 'up_to'):
            n_val = m.group('n')
            t = _parse_time_expr(n_val + ' ' + unit if ':' not in n_val else n_val)
            return {'trim_start': 0.0, 'trim_end': t}
        if kind == 'past':
            n_val = m.group('n')
            t = _parse_time_expr(n_val)
            end = video_duration if video_duration is not None else t
            return {'trim_start': t, 'trim_end': end}
        if kind == 'everything_except':
            continue

    # 3. One-sided: "start at 1:30", "1:30 onwards", "until 2:00", "trim to 30 seconds"
    for pat in _START_ONLY_PATTERNS:
        m = pat.search(seg)
        if m:
            return {'trim_start': _parse_time_expr(m.group('t'))}
    for pat in _END_ONLY_PATTERNS:
        m = pat.search(seg)
        if m:
            return {'trim_start': 0.0, 'trim_end': _parse_time_expr(m.group('t'))}

    # 3b. Duration patterns: "for 30 seconds" → start=0
    for pat in DURATION_PATTERNS:
        m = pat.search(seg)
        if m:
            try:
                dur = _parse_time_expr(m.group('dur').strip())
                return {'trim_start': 0.0, 'trim_end': dur}
            except Exception:
                continue

    # 4. Ambiguous "cut at X" — ask the user which side to keep.
    m = CUT_AT_PATTERN.search(seg)
    if m:
        t_str = m.group('t')
        unit = m.group('unit') or 's'
        try:
            t = _parse_time_expr(t_str + ' ' + unit if ':' not in t_str else t_str)
            t_disp = _fmt_time(t)
            return ClarificationError(
                reason=f"Cut at {t_disp} — keep the part before or after?",
                options=[f"keep before {t_disp}", f"keep after {t_disp}"],
                code='cut_at_ambiguous',
            )
        except Exception:
            pass

    return {}


# ---------------------------------------------------------------------------
# Segment → field dict
# ---------------------------------------------------------------------------

# Ambiguous requests that need clarification (matched post-normalization)
# "bigger" is only ambiguous when NOT qualified by a filesize expression like "no bigger than N mb"
_AMBIGUOUS_PATTERNS: list[tuple[re.Pattern, ClarificationError]] = [
    (
        re.compile(r'(?<!% )(?<!percent )\bsmaller\b(?!\s+than\s+\d)', re.IGNORECASE),
        ClarificationError(
            reason="Do you mean smaller resolution or smaller filesize?",
            options=["smaller resolution", "smaller filesize"],
            source="smaller",
        ),
    ),
    (
        re.compile(r'(?<!no )\bbigger\b(?!\s+than\s+\d)', re.IGNORECASE),
        ClarificationError(
            reason="Do you mean bigger resolution or larger filesize target?",
            options=["bigger resolution", "larger filesize"],
            source="bigger",
        ),
    ),
]

# Size words that say which size they mean are not ambiguous.
_SIZE_WORD_REWRITES: list[tuple[re.Pattern, str]] = [
    (re.compile(r'\b(?:make\s+(?:it\s+)?)?(?:smaller|lower|reduced?)\s+(?:file\s*size|file|size)\b'), 'compress'),
    (re.compile(r'\b(?:make\s+)?(?:the\s+|its\s+)?(?:file\s*size|file|size)\s+smaller\b'), 'compress'),
    (re.compile(r'\b(?:make\s+(?:it\s+)?)?(?:smaller|lower)\s+(?:resolution|dimensions)\b'), 'half resolution'),
    (re.compile(r'\b(?:make\s+(?:it\s+)?)?(?:bigger|larger|higher)\s+(?:resolution|dimensions)\b'), 'double resolution'),
    (re.compile(r'\b(?:make\s+(?:it\s+)?)?(?:bigger|larger)\s+(?:file\s*size|file|size)\b'), 'high quality'),
]
_COMPRESS_HINT_RE = re.compile(r'\b(?:' + '|'.join(re.escape(v) for v in COMPRESS_VERBS if ' ' not in v and v != 'flatten') + r')\b')


# "from mkv to webm": the source isn't part of the request, and would otherwise be
# picked up as the target by whichever extractor reaches it first.
_FORMAT_WORDS = sorted(
    {a.lower() for aliases in FORMAT_ALIASES.values() for a in aliases if ' ' not in a},
    key=len, reverse=True,
)
_SOURCE_FORMAT_RE = re.compile(
    r'\bfrom\s+(?:an?\s+)?(?:' + '|'.join(re.escape(w) for w in _FORMAT_WORDS)
    + r'|\d{3,4}p|[248]k)\s+(?=(?:to|into)\b)'
)
_SOURCE_RES_RE = re.compile(r'\bfrom\s+(\d{3,4})\s+to\s+(\d{3,4})\b(?!\s*(?:s|sec|m|min|h)\w*\b)')


def _drop_source_format(text: str) -> str:
    text = _SOURCE_FORMAT_RE.sub('', text)

    def res(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        if a in _RES_NUMBERS and b in _RES_NUMBERS and int(a) > int(b):
            return f'to {b}'
        return m.group(0)

    return _SOURCE_RES_RE.sub(res, text)


def _resolve_size_words(text: str) -> str:
    text = _drop_source_format(text)
    for pat, repl in _SIZE_WORD_REWRITES:
        text = pat.sub(repl, text)
    # "compress it to make it smaller" already said which size it means.
    if _COMPRESS_HINT_RE.search(text) or any(p.search(text) for p in FILESIZE_PATTERNS):
        text = re.sub(r'\b(?:to\s+)?(?:make\s+(?:it\s+)?)?smaller\b(?!\s+than\s+\d)', ' ', text)
        text = re.sub(r'\s+', ' ', text).strip()
    return text


def _extract_download_params(text: str) -> dict:
    """Extract download-specific fields from full request text when a URL is present.

    Handles quality keywords (best/worst/audio_only), subtitles, playlist,
    thumbnail, and metadata.  Resolution is handled per-segment via the
    'download' intent branch in _parse_segment.
    """
    params: dict = {}
    tl = text.lower()

    # Quality keywords (best/worst/audio_only) — check longest phrases first
    for quality_val, phrases in QUALITY_KEYWORDS.items():
        for phrase in sorted(phrases, key=len, reverse=True):
            if re.search(re.escape(phrase.lower()), tl):
                if quality_val == 'audio_only':
                    params['download_audio_only'] = True
                elif 'download_quality' not in params:
                    params['download_quality'] = quality_val
                break

    # Auto subs (check before regular subs to avoid double-match)
    for kw in SUB_AUTO_KEYWORDS:
        if kw.lower() in tl:
            params['download_subs'] = True
            params['download_sub_auto'] = True
            break

    # Regular subs
    if 'download_subs' not in params:
        for kw in SUB_KEYWORDS:
            if kw.lower() in tl:
                params['download_subs'] = True
                params.setdefault('download_sub_lang', 'en')
                break

    # Explicit sub language: "with english subs", "in japanese subtitles"
    m = SUB_LANG_RE.search(text)
    if m:
        params['download_subs'] = True
        params['download_sub_lang'] = SUB_LANG_MAP.get(m.group(1).lower(), 'en')

    # Playlist
    for kw in PLAYLIST_KEYWORDS.get('force_playlist', []):
        if kw.lower() in tl:
            params['download_playlist'] = True
            break
    if 'download_playlist' not in params:
        for kw in PLAYLIST_KEYWORDS.get('single_only', []):
            if kw.lower() in tl:
                params['download_playlist'] = False
                break

    # Thumbnail
    for kw in THUMBNAIL_KEYWORDS:
        if kw.lower() in tl:
            params['download_thumbnail'] = True
            break

    # Metadata
    for kw in METADATA_KEYWORDS:
        if kw.lower() in tl:
            params['download_metadata'] = True
            break

    return params


def _parse_segment(
    segment: str, intent: str | None, video_duration: float | None
) -> dict | ClarificationError:
    """Convert a single intent segment into a field dict for EditPlan."""
    fields: dict = {}

    # Check ambiguous patterns first
    for pat, err in _AMBIGUOUS_PATTERNS:
        if pat.search(segment):
            return err

    trim_result = _extract_trim(segment, video_duration)
    if isinstance(trim_result, ClarificationError):
        return trim_result
    fields.update(trim_result)

    if intent == 'record':
        fields['record_screen'] = True
        # Promote any trim_end → record_duration, then clear it (not a file trim)
        if fields.get('trim_end'):
            fields['record_duration'] = fields.pop('trim_end')
        fields.pop('trim_start', None)
        if 'record_duration' not in fields:
            m = _RECORD_TIME_RE.search(segment)
            if m:
                fields['record_duration'] = _parse_time_expr(m.group(0))
        return fields

    # Spatial crop — aspect ratios and explicit crop+dims.  A timestamp like "16:9"
    # is only an aspect ratio if nothing here was read as a trim, or "crop" was said.
    has_dims = False
    if not trim_result or _CROP_VERB_RE.search(segment):
        crop_fields = _extract_crop(segment)
        if crop_fields:
            fields.update(crop_fields)
            has_dims = True

    # Explicit dimensions win over the synonym list, which would read "1920 x 1080" as 1080p.
    resize_fields: dict = {}
    if not has_dims:
        resize_fields = _extract_resize(segment)
    explicit_dims = any(k in resize_fields for k in ('target_width', 'target_height'))
    if not has_dims and not explicit_dims:
        res = _extract_resolution(segment, allow_bare=not trim_result)
        if res:
            fields['target_resolution'] = res

    if intent == 'extract_audio':
        # Intent already established — don't re-run verb detection.
        fields['extract_audio'] = True
        audio_fmt = _extract_format(segment)
        if audio_fmt in _AUDIO_FORMATS:
            fields['audio_format'] = audio_fmt
    elif intent == 'download':
        # Resolution → download_quality so it doesn't conflict with post-download resize
        # Also clear target_resolution set by the early unconditional extraction above.
        res = _extract_resolution(segment)
        if res:
            fields.pop('target_resolution', None)
            fields['download_quality'] = res

        fmt = _extract_format(segment)
        if fmt and fmt not in _AUDIO_FORMATS:
            fields['download_format'] = fmt
        elif fmt and fmt in _AUDIO_FORMATS:
            # Audio format specified → treat as audio-only; normalizer converts to download_audio_only
            fields['extract_audio'] = True
            fields['audio_format'] = fmt

        # Audio extraction in download context (normalizer will convert to download_audio_only)
        audio_flag, audio_fmt = _extract_audio(segment)
        if audio_flag:
            fields['extract_audio'] = True
            if audio_fmt:
                fields['audio_format'] = audio_fmt

        # Post-download ffmpeg ops may still be requested in the same segment
        preset = _extract_preset(segment)
        if preset:
            fields['target_preset'] = preset
        filesize = _extract_filesize(segment)
        if filesize is not None:
            fields['target_filesize_mb'] = filesize
    else:
        fmt = _extract_format(segment)
        if fmt:
            fields['target_format'] = fmt

        # Arbitrary resize dimensions / scale percentage
        # Only apply if no preset resolution already set (preset takes priority)
        if resize_fields and not fields.get('target_resolution'):
            fields.update(resize_fields)

        audio_flag, audio_fmt = _extract_audio(segment)
        if audio_flag:
            fields['extract_audio'] = True
            if audio_fmt:
                fields['audio_format'] = audio_fmt

    preset = _extract_preset(segment)
    if preset:
        fields['target_preset'] = preset

    filesize = _extract_filesize(segment)
    if filesize is not None:
        fields['target_filesize_mb'] = filesize

    if intent == 'compress':
        fields['compress'] = True
        # Bare compress with no filesize and no preset → default to youtube
        if 'target_filesize_mb' not in fields and 'target_preset' not in fields:
            fields['target_preset'] = 'youtube'

    return fields


# ---------------------------------------------------------------------------
# Plan merging
# ---------------------------------------------------------------------------

_MERGEABLE_FIELDS = {f.name for f in dataclasses.fields(EditPlan)} - {'inputs', 'corrections', 'warnings'}

_CONFLICT_LABELS = {
    'target_resolution': 'resolutions', 'target_format': 'formats', 'target_preset': 'presets',
    'target_filesize_mb': 'size targets', 'trim_start': 'start times', 'trim_end': 'end times',
    'speed': 'speeds', 'rotate': 'rotations', 'audio_format': 'audio formats',
    'video_codec': 'codecs', 'fps': 'frame rates', 'quality': 'quality levels',
}


def _merge_plans(plans: list[dict]) -> dict | ClarificationError:
    """Merge multiple segment field dicts into one.

    Returns ClarificationError if any field has conflicting values across segments.
    """
    merged: dict = {}
    for plan in plans:
        for key, value in plan.items():
            if key not in _MERGEABLE_FIELDS:
                continue
            if key == 'delete_ranges':
                merged.setdefault(key, []).extend(value)
            elif key == 'crop_edges':
                merged.setdefault(key, {}).update(value)
            elif key in merged:
                if merged[key] != value:
                    label = _CONFLICT_LABELS.get(key, f"values for '{key}'")
                    return ClarificationError(
                        reason=f"You asked for two different {label}: {merged[key]} and {value}. Which one?",
                        code='conflicting_intent',
                    )
            else:
                merged[key] = value
    return merged


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

_BARE_RANGE_RE = re.compile(
    r'^(?P<a>\d+:\d+(?::\d+)?(?:\.\d+)?|\d+(?:\.\d+)?\s*' + _UNIT_ALT + r'?)\s*(?:to|-|—|through|thru)\s*'
    r'(?P<b>\d+:\d+(?::\d+)?(?:\.\d+)?|\d+(?:\.\d+)?\s*' + _UNIT_ALT + r'?)$',
    re.IGNORECASE,
)
_UNSUPPORTED = [(re.compile(p, re.IGNORECASE), msg) for p, msg in KNOWN_UNSUPPORTED.items()]
# Words that carry no instruction: a segment of only these has nothing left to understand.
_EMPTY_WORDS = frozenset(
    'a an and the it this that these those them my me to of on in at by for with from up down out now '
    'please video videos file files clip clips movie film song one thing whole also make set add use '
    'using apply do give turn get be is are was will should can want need have'.split()
)
_VIDEO_FIELDS = (
    'target_resolution', 'target_width', 'target_height', 'target_scale_pct', 'crop_w', 'crop_h',
    'crop_aspect', 'crop_edges', 'auto_crop', 'pad_aspect', 'rotate', 'flip_h', 'flip_v', 'grayscale',
    'sepia', 'invert', 'brightness', 'contrast', 'saturation', 'blur', 'sharpen', 'stabilize',
    'deinterlace', 'fade_in', 'fade_out', 'fps', 'speed', 'reverse', 'delete_ranges', 'overlay_text',
    'watermark', 'volume', 'volume_db', 'normalize_audio', 'trim_silence', 'denoise', 'audio_mode',
    'audio_delay', 'target_filesize_mb', 'target_size_pct', 'target_preset', 'quality', 'crf',
    'video_codec', 'video_bitrate_kbps', 'hw_accel', 'audio_channels', 'audio_bitrate_kbps',
    'audio_sample_rate', 'compress', 'loop_count', 'loop_duration', 'make_gif',
)
_CODEC_CONTAINERS = {'webm': {'vp9', 'av1'}, 'avi': {'h264'}, 'wmv': set(), 'flv': {'h264'}, 'mpg': set(), 'ts': {'h264', 'h265'}}


def _meaningful(text: str) -> str:
    """text with the empty words removed."""
    return ' '.join(w for w in text.split() if w not in _EMPTY_WORDS)


def _unknown_request() -> ClarificationError:
    return ClarificationError(reason="I couldn't understand that request.", code='unrecognized')


def _assign_files(
    files: list[Path], merged: dict, is_merge: bool
) -> tuple[list[Path], ClarificationError | None]:
    """Sort inputs into the main input(s) and side files (subtitles, logo, music)."""
    def by_ext(exts) -> list[Path]:
        return [f for f in files if f.suffix.lower() in exts]

    subs, images, audio = by_ext(SUBTITLE_EXTS), by_ext(IMAGE_EXTS), by_ext(AUDIO_EXTS)
    video = by_ext(VIDEO_EXTS)
    # Files with no known extension are taken at their word, as main inputs.
    known = set(subs) | set(images) | set(audio) | set(video)
    main = [f for f in files if f not in subs]

    mode = merged.get('subtitle_mode')
    if subs and mode not in ('embed', 'extract', 'remove'):
        merged['subtitle_mode'] = mode = 'burn'
    if mode in ('burn', 'embed'):
        if not subs:
            for f in video or files:
                for ext in ('.srt', '.ass', '.vtt'):
                    if f.with_suffix(ext).exists():
                        subs = [f.with_suffix(ext)]
                        break
        if not subs:
            return main, ClarificationError(
                reason="Which subtitle file? Pass it too, for example: add subtitles subs.srt clip.mp4",
                code='no_subtitle_file',
            )
        merged['subtitle_file'] = subs[0]

    # An image next to a video is a watermark; an image next to audio is cover art.
    if images and (video or merged.get('watermark')) and not (len(images) == len(files)):
        if video:
            merged['watermark'] = True
            merged['watermark_file'] = images[0]
            main = [f for f in main if f != images[0]]
    elif merged.get('watermark') and not images:
        return main, ClarificationError(
            reason="Which image? Pass it too, for example: add watermark logo.png clip.mp4",
            code='no_watermark_file',
        )
    if merged.get('watermark') and not merged.get('watermark_file'):
        return main, ClarificationError(
            reason="Which video should get the watermark?",
            code='no_input_file',
        )

    mode = merged.get('audio_mode')
    if not mode and is_merge and video and len(audio) == 1 and len(video) == 1:
        merged['audio_mode'] = mode = 'replace'
    if mode:
        if not audio:
            return main, ClarificationError(
                reason="Which audio file? Pass it too, for example: add background music song.mp3 clip.mp4",
                code='no_audio_file',
            )
        if not video:
            return main, ClarificationError(
                reason="Which video should get the new audio? Pass it too.",
                code='no_input_file',
            )
        merged['audio_file'] = audio[0]
        main = [f for f in main if f != audio[0]]
    elif images and audio and not video and len(images) == 1 and len(audio) == 1:
        merged['still_image'] = True
        main = [images[0], audio[0]]
    return main, None


def _validate(merged: dict, is_merge: bool) -> ClarificationError | None:
    start, end = merged.get('trim_start'), merged.get('trim_end')
    if start is not None and end is not None and end <= start:
        return ClarificationError(
            reason=f"That range ends before it starts ({_fmt_time(start)} to {_fmt_time(end)}).",
            code='trim_range_invalid',
            options=[f"from {_fmt_time(end)} to {_fmt_time(start)}"] if end < start else None,
        )
    for a, b in merged.get('delete_ranges', []):
        if b <= a:
            return ClarificationError(
                reason=f"That range ends before it starts ({_fmt_time(a)} to {_fmt_time(b)}).",
                code='trim_range_invalid',
            )
    speed = merged.get('speed')
    if speed is not None and not 0.01 <= speed <= 100:
        return ClarificationError(
            reason=f"A speed of {speed:g}x is out of range. Use something from 0.01x to 100x.",
            code='speed_out_of_range',
        )
    if merged.get('loop_count') is not None and merged['loop_count'] < 1:
        return ClarificationError(reason="Loop count has to be at least 1.", code='loop_out_of_range')
    if merged.get('split_parts') is not None and merged['split_parts'] < 2:
        return ClarificationError(reason="Splitting needs at least 2 parts.", code='split_out_of_range')
    if (merged.get('loop_count') or merged.get('loop_duration')) and (start or end):
        return ClarificationError(
            reason="Trimming and looping in one go isn't supported yet. Trim first, then loop the result.",
            code='loop_trim_unsupported',
        )
    codec, fmt = merged.get('video_codec'), merged.get('target_format')
    if codec and fmt in _CODEC_CONTAINERS and codec not in _CODEC_CONTAINERS[fmt]:
        allowed = sorted(_CODEC_CONTAINERS[fmt])
        hint = f" Use {' or '.join(allowed)} for {fmt}." if allowed else ''
        return ClarificationError(
            reason=f"{codec} doesn't go in a {fmt} file.{hint}",
            code='codec_container_mismatch',
        )
    if merged.get('crossfade') and not is_merge:
        merged.pop('crossfade')
        merged.setdefault('warnings', []).append("Crossfades only apply when merging, so I skipped it.")
    return None


def parse(
    text: str,
    files: list[Path] | None = None,
    video_duration: float | None = None,
    url: str | None = None,
    autocorrect: bool = True,
) -> EditPlan | ClarificationError:
    """Convert a natural-language edit request to an EditPlan.

    Args:
        text: User's edit request in natural language.
        files: Input file paths. For single-input tasks, parser uses files[0].
               For merge, uses the full list. If None/empty and task needs
               input, returns ClarificationError(code='no_input_file').
               Subtitle, image and audio files needed by an operation are
               sorted out of the list and into their own plan fields.
        video_duration: Video length in seconds. Required for relative-time
                        patterns like 'last 2 minutes'.
        url: Download URL (yt-dlp). When set, enables download mode and
             populates download_* fields on the returned EditPlan.
        autocorrect: Fix typos before parsing.

    Returns:
        EditPlan on success, ClarificationError when clarification is needed.
    """
    has_files = bool(files)
    resolved_files: list[Path] = list(files) if files else []

    overlay_fields, text = extract_text_overlay(text)

    corrections: list[tuple[str, str]] = []
    if autocorrect:
        spelled = correct_spelling(text)
        text = spelled.text
        corrections = spelled.corrections
        if spelled.ambiguous:
            token, options = spelled.ambiguous[0]
            return ClarificationError(
                reason=f"I don't know '{token}'. Did you mean {' or '.join(options)}?",
                code='did_you_mean',
                options=options,
                source=token,
            )

    normalized = _resolve_size_words(normalize(text))

    for pat, (reason, code) in _UNSUPPORTED:
        if pat.search(normalized):
            return ClarificationError(reason=reason, code=code)

    # Check whole-text ambiguous patterns before splitting
    for pat, err in _AMBIGUOUS_PATTERNS:
        if pat.search(normalized):
            return err

    # Find param spans in normalized text, then split on sequencers
    param_spans = _find_param_spans(normalized)
    segments = _split_on_sequencers(normalized, param_spans)

    if not segments and not overlay_fields:
        return _unknown_request()

    segment_plans: list[dict] = [overlay_fields] if overlay_fields else []
    intents: list[str | None] = []
    warnings: list[str] = []
    deleting = False

    for seg in segments:
        # "remove 1:00-1:10 and 2:00-2:10": the second range is still a removal.
        bare = _BARE_RANGE_RE.match(seg)
        if bare and deleting:
            segment_plans.append({'delete_ranges': [
                (_parse_time_expr(bare.group('a')), _parse_time_expr(bare.group('b')))
            ]})
            continue

        extracted = extract_operations(seg, download=bool(url))
        if isinstance(extracted, ClarificationError):
            return extracted
        ops, residual = extracted
        deleting = 'delete_ranges' in ops or (deleting and not ops and not residual)

        # What's left after the operations may be only "the video" and the like, which
        # the fuzzy verb matcher would happily read as an instruction.
        meaningful = _meaningful(residual)
        if not meaningful:
            intent = None
            result: dict | ClarificationError = {}
        else:
            intent = _detect_intent(residual)
            result = _parse_segment(residual, intent, video_duration)
            if isinstance(result, ClarificationError):
                return result
        intents.append(intent)
        if not ops and not result and intent is None and meaningful:
            warnings.append(f"Ignored '{seg}': I didn't understand that part.")
        segment_plans.append({**ops, **result})

    # Merge all segments
    merged = _merge_plans(segment_plans)
    if isinstance(merged, ClarificationError):
        return merged

    # Determine inputs
    is_merge = 'merge' in intents
    main_files, file_error = _assign_files(resolved_files, merged, is_merge) if has_files else ([], None)
    if file_error:
        return file_error
    if merged.get('still_image'):
        plan_inputs = main_files
    elif is_merge:
        if not has_files:
            return ClarificationError(
                reason="Please specify the files to merge.",
                code='no_input_file',
            )
        if len(main_files) == 1 and not merged.get('audio_mode'):
            return ClarificationError(
                reason="Merging needs at least two files.",
                code='merge_needs_files',
            )
        plan_inputs = main_files
    else:
        # URL or screen-record mode supplies its own input — skip file guard
        is_record = merged.get('record_screen', False)
        if merged and not has_files and not url and not is_record:
            return ClarificationError(
                reason="No input file specified.",
                code='no_input_file',
            )
        plan_inputs = [main_files[0]] if main_files else []

    # Pure download/record with no other recognised fields is still valid
    if not merged and not is_merge and not url:
        return _unknown_request()

    # Normalize: if target_format is audio-only, route through extract_audio
    # so the builder emits -vn and the correct audio codec instead of video flags.
    if merged.get('target_format') in _AUDIO_FORMATS:
        merged['extract_audio'] = True
        if merged.get('audio_format') is None:
            merged['audio_format'] = merged['target_format']
        merged['target_format'] = None

    # --- URL / download post-processing ---
    if url:
        # Overlay download-specific params extracted from the full text
        dp = _extract_download_params(normalized)
        for k, v in dp.items():
            if not merged.get(k):  # don't overwrite values set by segment parsing
                merged[k] = v

        # target_resolution from a non-download segment → download_quality
        # (only when download_quality wasn't already set by a 'download' intent segment)
        if merged.get('target_resolution') and not merged.get('download_quality'):
            merged['download_quality'] = merged.pop('target_resolution')

        # target_format (video) → download_format (container for yt-dlp)
        if merged.get('target_format') and merged['target_format'] not in _AUDIO_FORMATS:
            if not merged.get('download_format'):
                merged['download_format'] = merged.pop('target_format')

        merged['download_url'] = url

        # Normalize: URL + extract_audio → download_audio_only (use yt-dlp -x path)
        if merged.get('extract_audio'):
            merged['download_audio_only'] = True
            merged['download_audio_format'] = merged.get('audio_format') or 'mp3'
            merged['extract_audio'] = False
            merged['audio_format'] = None

    invalid = _validate(merged, is_merge)
    if invalid:
        return invalid

    # A filter can't run on a copied stream.
    if merged.get('stream_copy'):
        blockers = [f for f in _VIDEO_FIELDS if merged.get(f)]
        if blockers or merged.get('extract_audio'):
            merged['stream_copy'] = False
            if blockers:
                warnings.append("That edit has to re-encode, so 'without re-encoding' doesn't apply.")

    plan = EditPlan(
        inputs=plan_inputs,
        **{k: v for k, v in merged.items() if k in _MERGEABLE_FIELDS},
    )
    plan.corrections = corrections
    plan.warnings = warnings + merged.get('warnings', [])
    return plan
