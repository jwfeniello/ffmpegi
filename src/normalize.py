from __future__ import annotations
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from vocabulary import (
    SLANG_MAP, ABBREVIATIONS, CONTRACTIONS,
    HEDGE_WORDS, FILLER_PHRASES, NUMBER_WORDS,
)


def _word_sub(text: str, mapping: dict[str, str]) -> str:
    for key in sorted(mapping, key=len, reverse=True):
        text = re.sub(r'\b' + re.escape(key) + r'\b', mapping[key], text, flags=re.IGNORECASE)
    return text


def _strip_phrases(text: str, phrases: list[str]) -> str:
    for phrase in sorted(phrases, key=len, reverse=True):
        text = re.sub(r'\b' + re.escape(phrase) + r'\b', ' ', text, flags=re.IGNORECASE)
    return text


# Also aspect ratios: without this, "4:3" reaches the slang map as "for:3".
_TIMESTAMP_RE = re.compile(r'\d+(?::\d+)+(?:\.\d+)?|\d+/\d+')
# Matches standalone integers and decimals (e.g. "2", "30", "1.5") that should
# not be treated as SLANG_MAP keys like "2"→"to" or "4"→"for".
_BARE_NUMBER_RE = re.compile(r'(?<![:\w])\d+(?:\.\d+)?(?![\w:])')

# Phrases rewritten before anything else, mostly so "and" inside them can't split the request.
_PRE_REWRITES: list[tuple[re.Pattern, str]] = [
    (re.compile(r'\bblack\s*(?:and|&|n)\s*white\b|\bb\s*[&/]\s*w\b'), 'grayscale'),
    (re.compile(r'\bfade\s+in\s*(?:and|&|n)\s*(?:fade\s+)?out\b'), 'fade in out'),
    (re.compile(r'\bgreyscale\b'), 'grayscale'),
    (re.compile(r'\bcolour'), 'color'),
    (re.compile(r'\bcentre\b'), 'center'),
    (re.compile(r'\bnormalise'), 'normalize'),
    (re.compile(r'\bstabilise'), 'stabilize'),
    (re.compile(r'[“”"]'), ' '),
    # Clause punctuation acts like "and"; a comma between digits does not.
    (re.compile(r'(?<!\d)\s*[,;]\s*|\s*[,;]\s*(?!\d)'), ' and '),
    (re.compile(r'\s[&+]\s'), ' and '),
    (re.compile(r'[!?]+|\.+(?=\s|$)'), ' '),
]

_UNIT_S = r'(?:s|sec|secs|seconds?)'
_UNIT_M = r'(?:m|min|mins|minutes?)'
_UNIT_H = r'(?:h|hr|hrs|hours?)'


def _hms(h: str | None, m: str | None, s: str | None) -> str:
    total = float(h or 0) * 3600 + float(m or 0) * 60 + float(s or 0)
    return f'{int(total)} seconds' if total == int(total) else f'{total} seconds'


_COMPOUND_TIME_RES: list[tuple[re.Pattern, object]] = [
    # "1h 20m 5s", "1 hours and 20 minutes"
    (re.compile(
        rf'\b(?P<h>\d+(?:\.\d+)?)\s*{_UNIT_H}\s*(?:and\s+)?(?P<m>\d+(?:\.\d+)?)\s*{_UNIT_M}'
        rf'(?:\s*(?:and\s+)?(?P<s>\d+(?:\.\d+)?)\s*{_UNIT_S})?\b'),
     lambda m: _hms(m.group('h'), m.group('m'), m.group('s'))),
    # "1m30s", "2 minutes 30 seconds", "2 minutes and 30 seconds"
    (re.compile(
        rf'\b(?P<m>\d+(?:\.\d+)?)\s*{_UNIT_M}\s*(?:and\s+)?(?P<s>\d+(?:\.\d+)?)\s*{_UNIT_S}\b'),
     lambda m: _hms(None, m.group('m'), m.group('s'))),
]

_FUZZY_TIME_RES: list[tuple[re.Pattern, str]] = [
    (re.compile(r'\b(?:a\s+|the\s+)?minute\s+and\s+a\s+half\b'), '90 seconds'),
    (re.compile(r'\b(?:an\s+|the\s+)?hour\s+and\s+a\s+half\b'), '90 minutes'),
    (re.compile(r'\bhalf\s+(?:a\s+)?second\b'), '0.5 seconds'),
    (re.compile(r'\bhalf\s+(?:a\s+)?minute\b'), '30 seconds'),
    (re.compile(r'\bhalf\s+(?:an\s+)?hour\b'), '30 minutes'),
    (re.compile(r'\bevery\s+(second|minute|hour)\b'), r'every 1 \1s'),
    (re.compile(r'\ba\s+quarter\s+of\s+an\s+hour\b|\bquarter\s+of\s+an\s+hour\b'), '15 minutes'),
    # "first minute", "the last hour"
    (re.compile(r'\b(first|last|middle)\s+(second|minute|hour)\b'), r'\1 1 \2s'),
    (re.compile(r'\b(?:a|an)\s+(second|minute|hour)\b'), r'1 \1s'),
]

_AND_A_HALF_RE = re.compile(r'\b(\d+|[a-z]+)\s+and\s+a\s+half\s+(seconds?|minutes?|hours?)\b')

_NUMBER_KEYS = sorted(
    (k for k in NUMBER_WORDS if k not in ('a', 'an', 'hundred', 'thousand', 'million')),
    key=len, reverse=True,
)
_NUMBER_ALT = '|'.join(re.escape(k) for k in _NUMBER_KEYS)
# Number words only become digits next to something countable, so "one" in
# "just this one" and "second" in "second clip" stay words.
_COUNTED_NOUNS = (
    r'seconds?|minutes?|hours?|times?|x|parts?|pieces?|segments?|clips?|chunks?|sections?|'
    r'degrees?|percent|fps|frames?|megabytes?|gigabytes?|megs?|gigs?'
)
_COMPOUND_WORD_NUM_RE = re.compile(
    r'\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[\s-]'
    r'(one|two|three|four|five|six|seven|eight|nine)\b(?=\s+(?:' + _COUNTED_NOUNS + r')\b)'
)
_WORD_NUM_RE = re.compile(r'\b(' + _NUMBER_ALT + r')\b(?=\s+(?:' + _COUNTED_NOUNS + r')\b)')
_AFTER_VERB_NUM_RE = re.compile(
    r'\b(rotate|into|in|by|to|at|every)\s+(' + _NUMBER_ALT + r')\b(?=\s*$|\s+(?:and|then)\b)'
)


def _post_rewrites(text: str) -> str:
    for pat, repl in _FUZZY_TIME_RES:
        text = pat.sub(repl, text)
    text = _COMPOUND_WORD_NUM_RE.sub(
        lambda m: str(NUMBER_WORDS[m.group(1)] + NUMBER_WORDS[m.group(2)]), text
    )
    text = _WORD_NUM_RE.sub(lambda m: str(NUMBER_WORDS[m.group(1)]), text)
    text = _AFTER_VERB_NUM_RE.sub(lambda m: f'{m.group(1)} {NUMBER_WORDS[m.group(2)]}', text)

    def and_a_half(m: re.Match) -> str:
        whole = NUMBER_WORDS.get(m.group(1), m.group(1))
        return f'{whole}.5 {m.group(2)}' if str(whole).isdigit() else m.group(0)

    text = _AND_A_HALF_RE.sub(and_a_half, text)
    for pat, fn in _COMPOUND_TIME_RES:
        text = pat.sub(fn, text)
    return text


def normalize(text: str) -> str:
    text = text.lower()

    for pat, repl in _PRE_REWRITES:
        text = pat.sub(repl, text)

    # Protect timestamps (e.g. "1:30", "2:45") by replacing them with
    # placeholders before word-level substitutions, then restoring them.
    timestamps = _TIMESTAMP_RE.findall(text)
    placeholders: list[str] = []
    for i, ts in enumerate(timestamps):
        ph = f'__TS{i}__'
        placeholders.append(ph)
        text = text.replace(ts, ph, 1)

    # Protect bare numbers (e.g. "2", "30", "25") so SLANG_MAP entries like
    # "2"→"to" and "4"→"for" do not corrupt numeric values in the text.
    bare_numbers: list[str] = _BARE_NUMBER_RE.findall(text)
    num_placeholders: list[str] = []
    for i, num in enumerate(bare_numbers):
        ph = f'__NUM{i}__'
        num_placeholders.append(ph)
        text = re.sub(r'(?<![:\w])' + re.escape(num) + r'(?![\w:])', ph, text, count=1)

    text = _word_sub(text, CONTRACTIONS)
    text = _word_sub(text, SLANG_MAP)
    text = _word_sub(text, ABBREVIATIONS)

    # Restore bare numbers before ABBREVIATIONS further expands units
    # Actually restore after ABBREVIATIONS since units like "m"→"minutes" act on words
    # We restore after all substitutions
    for ph, num in zip(num_placeholders, bare_numbers):
        text = text.replace(ph, num)
    text = _strip_phrases(text, FILLER_PHRASES)
    text = _strip_phrases(text, HEDGE_WORDS)

    # Restore timestamps
    for ph, ts in zip(placeholders, timestamps):
        text = text.replace(ph, ts)

    text = re.sub(r'\s+', ' ', text).strip()
    text = _post_rewrites(text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text
