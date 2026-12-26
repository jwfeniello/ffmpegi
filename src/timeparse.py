from __future__ import annotations
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from vocabulary import NUMBER_WORDS

try:
    from word2number import w2n as _w2n
    _HAS_W2N = True
except ImportError:
    _HAS_W2N = False


def _parse_timestamp(s: str) -> float:
    """Parse 'MM:SS', 'HH:MM:SS', 'MM:SS.mmm', or bare seconds string."""
    s = s.strip()
    if ':' in s:
        parts = s.split(':')
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    return float(s)


_UNIT_TO_SECS: dict[str, float] = {
    's': 1, 'sec': 1, 'secs': 1, 'second': 1, 'seconds': 1,
    'm': 60, 'min': 60, 'mins': 60, 'minute': 60, 'minutes': 60,
    'h': 3600, 'hr': 3600, 'hrs': 3600, 'hour': 3600, 'hours': 3600,
}

_TIME_EXPR_PATTERN = re.compile(
    r'(?P<n>[0-9.]+)\s*(?P<unit>s|sec|secs|seconds|m|min|mins|minutes|h|hr|hrs|hours)',
    re.IGNORECASE,
)

_WORD_TIME_PATTERN = re.compile(
    r'(?P<n_words>[a-z][a-z\s-]+?)\s+(?P<unit>seconds?|minutes?|hours?)',
    re.IGNORECASE,
)


def _parse_time_expr(s: str) -> float:
    """Parse a time expression that may include unit words or word-numbers.

    Examples: '30 seconds', '2 minutes', 'two minutes thirty seconds', '1:30'
    """
    s = s.strip()

    # Timestamp shortcut
    if re.match(r'^\d+:\d', s):
        return _parse_timestamp(s)

    total = 0.0
    found_any = False

    # Numeric unit matches: "30 seconds", "2 min"
    for m in _TIME_EXPR_PATTERN.finditer(s):
        unit = m.group('unit').lower()
        total += float(m.group('n')) * _UNIT_TO_SECS.get(unit, 1)
        found_any = True

    if found_any:
        return total

    # Word-number unit matches: "two minutes thirty seconds"
    for m in _WORD_TIME_PATTERN.finditer(s):
        n_words = m.group('n_words').strip()
        unit = m.group('unit').lower().rstrip('s')  # normalise plural
        multiplier = {'second': 1, 'minute': 60, 'hour': 3600}.get(unit, 1)
        n: float | None = None
        if _HAS_W2N:
            try:
                n = float(_w2n.word_to_num(n_words))
            except Exception:
                pass
        if n is None:
            n = float(NUMBER_WORDS.get(n_words.lower(), 0) or 0)
        total += n * multiplier
        found_any = True

    if found_any:
        return total

    # Bare number fallback
    try:
        return float(s)
    except ValueError:
        return 0.0


_NUMBER_WORD_ALT = '|'.join(
    sorted((re.escape(k) for k in NUMBER_WORDS if ' ' not in k and k not in ('a', 'an')), key=len, reverse=True)
)
_LOOKS_LIKE_TIME_RE = re.compile(
    r'^(?:\d+:\d+(?::\d+)?(?:\.\d+)?'
    r'|\d+(?:\.\d+)?\s*(?:s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?)?'
    r'|(?:(?:' + _NUMBER_WORD_ALT + r')[\s-]*)+(?:seconds?|minutes?|hours?)(?:\s+(?:(?:' + _NUMBER_WORD_ALT + r')[\s-]*)+(?:seconds?|minutes?|hours?))*'
    r')$',
    re.IGNORECASE,
)


def looks_like_time(s: str) -> bool:
    """True when s is a time rather than a word caught by a loose 'from X to Y' pattern."""
    return bool(_LOOKS_LIKE_TIME_RE.match(s.strip()))


def fmt_time(secs: float) -> str:
    """Format seconds as a compact human-readable time string."""
    if secs < 60:
        return f"{int(secs)}s" if secs == int(secs) else f"{secs:.1f}s"
    m_part, s_part = divmod(int(secs), 60)
    h_part, m_part = divmod(m_part, 60)
    if h_part:
        return f"{h_part}:{m_part:02d}:{s_part:02d}"
    return f"{m_part}:{s_part:02d}"
