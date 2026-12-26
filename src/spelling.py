"""Spelling correction and "did you mean" suggestions."""
from __future__ import annotations
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from rapidfuzz import fuzz, process
from rapidfuzz.distance import OSA

from vocabulary import (
    TRIM_VERBS, CONVERT_VERBS, RESIZE_VERBS, COMPRESS_VERBS, EXTRACT_AUDIO_VERBS,
    MERGE_VERBS, DOWNLOAD_VERBS, RECORD_VERBS, CROP_VERBS, FORMAT_ALIASES,
    OPERATION_WORDS, COMMON_WORDS, SLANG_MAP, ABBREVIATIONS, CONTRACTIONS,
    HEDGE_WORDS, FILLER_PHRASES, SEQUENCERS, NUMBER_WORDS, EXAMPLE_COMMANDS,
    RANGE_PATTERNS, DURATION_PATTERNS, RELATIVE_TIME_PATTERNS, FILESIZE_PATTERNS,
    PRESET_TRIGGERS, RESOLUTION_SYNONYMS, QUALITY_KEYWORDS, SUB_KEYWORDS, SUB_AUTO_KEYWORDS,
    PLAYLIST_KEYWORDS, THUMBNAIL_KEYWORDS, METADATA_KEYWORDS, SUB_LANG_MAP,
)
from operations import _RULES, _TEXT_RE

_WORD_RE = re.compile(r"[a-z0-9']+")
# A word on its own: not part of a path, a timestamp, a filename or a URL.
_TOKEN_RE = re.compile(r"(?<![\w:./\\-])[a-zA-Z][a-zA-Z0-9']*(?![\w:/\\.-])")


def _words(phrases) -> set[str]:
    out: set[str] = set()
    for phrase in phrases:
        out.update(w for w in _WORD_RE.findall(phrase.lower()) if len(w) > 1)
    return out


# Words we correct towards.  Longer forms only, so a typo can't land on a word like "of".
_TARGETS: frozenset[str] = frozenset(
    w for w in (
        _words(TRIM_VERBS) | _words(CONVERT_VERBS) | _words(RESIZE_VERBS) | _words(COMPRESS_VERBS)
        | _words(EXTRACT_AUDIO_VERBS) | _words(MERGE_VERBS) | _words(DOWNLOAD_VERBS)
        | _words(RECORD_VERBS) | _words(CROP_VERBS) | _words(OPERATION_WORDS)
        | set(FORMAT_ALIASES)
    )
    if len(w) >= 3 and w not in COMMON_WORDS
)


def _pattern_words(patterns) -> set[str]:
    """Literal words in regex sources: anything a pattern looks for must survive spell-check."""
    out: set[str] = set()
    for pat in patterns:
        source = re.sub(r'\\[a-zA-Z]|\(\?P<\w+>', ' ', pat.pattern)
        out.update(re.findall(r'[a-z]{3,}', source.lower()))
    return out


# Everything else we recognise and must leave alone.
_KNOWN: frozenset[str] = frozenset(
    _TARGETS | COMMON_WORDS | _words(SLANG_MAP) | _words(ABBREVIATIONS) | _words(CONTRACTIONS)
    | _words(HEDGE_WORDS) | _words(FILLER_PHRASES) | _words(SEQUENCERS) | _words(NUMBER_WORDS)
    | _words(a for fmts in FORMAT_ALIASES.values() for a in fmts)
    | _words(t for ts in PRESET_TRIGGERS.values() for t in ts)
    | _words(t for ts in RESOLUTION_SYNONYMS.values() for t in ts)
    | _words(t for ts in QUALITY_KEYWORDS.values() for t in ts)
    | _words(t for ts in PLAYLIST_KEYWORDS.values() for t in ts)
    | _words(SUB_KEYWORDS) | _words(SUB_AUTO_KEYWORDS) | _words(THUMBNAIL_KEYWORDS)
    | _words(METADATA_KEYWORDS) | _words(SUB_LANG_MAP)
    | _pattern_words(RANGE_PATTERNS) | _pattern_words(DURATION_PATTERNS) | _pattern_words(FILESIZE_PATTERNS)
    | _pattern_words(r['pattern'] for r in RELATIVE_TIME_PATTERNS)
    | _pattern_words(rule[0] for rule in _RULES) | _pattern_words([_TEXT_RE])
)
_ALPHA_TARGETS = sorted(w for w in _TARGETS if not any(c.isdigit() for c in w))
_DIGIT_TARGETS = sorted(w for w in _TARGETS if any(c.isdigit() for c in w))


@dataclass
class SpellResult:
    text: str
    corrections: list[tuple[str, str]] = field(default_factory=list)
    ambiguous: list[tuple[str, list[str]]] = field(default_factory=list)


def _max_distance(token: str) -> int:
    n = len(token)
    if n <= 5:
        return 1
    return 2


def _is_transposition(a: str, b: str) -> bool:
    return len(a) == len(b) and sorted(a) == sorted(b)


def _candidates(token: str) -> list[str]:
    """Closest target words for token, best first; several only when they truly tie."""
    has_digit = any(c.isdigit() for c in token)
    pool = _DIGIT_TARGETS if has_digit else _ALPHA_TARGETS
    limit = 1 if has_digit else _max_distance(token)
    hits = process.extract(token, pool, scorer=OSA.distance, score_cutoff=limit, limit=12)
    if not hits:
        return []
    # Three-letter words are too easy to hit by accident: only swapped letters count ("gfi"),
    # unless the word looks like a format name, where one wrong digit is the common typo.
    if len(token) <= 3 and not has_digit:
        hits = [h for h in hits if _is_transposition(token, h[0])]
        if not hits:
            return []
    best = min(h[1] for h in hits)
    tied = [h[0] for h in hits if h[1] == best]
    # A distance-2 fix on a different first letter is more often a different word.
    if best == 2:
        tied = [w for w in tied if w[0] == token[0]]
    if len(tied) > 1:
        same_first = [w for w in tied if w[0] == token[0]]
        if same_first:
            tied = same_first
    if len(tied) > 1:
        swapped = [w for w in tied if _is_transposition(token, w)]
        if swapped:
            tied = swapped
    return tied


def correct_spelling(text: str) -> SpellResult:
    """Fix typos in a request.  Unknown words with one clear match are replaced;
    those that tie between several are reported in .ambiguous and left as typed."""
    corrections: list[tuple[str, str]] = []
    ambiguous: list[tuple[str, list[str]]] = []

    def repl(m: re.Match) -> str:
        raw = m.group(0)
        token = raw.lower()
        if len(token) < 3 or "'" in token or token in _KNOWN:
            return raw
        options = _candidates(token)
        if len(options) == 1:
            if (token, options[0]) not in corrections:
                corrections.append((token, options[0]))
            return options[0]
        if len(options) > 1:
            ambiguous.append((token, sorted(options)))
        return raw

    return SpellResult(_TOKEN_RE.sub(repl, text), corrections, ambiguous)


def suggest_commands(text: str, limit: int = 3) -> list[str]:
    """Example requests closest to what the user typed."""
    examples = [req for _, req in EXAMPLE_COMMANDS]
    hits = process.extract(text.lower(), examples, scorer=fuzz.token_set_ratio, limit=limit * 3, score_cutoff=45)
    # Equal scores come back in list order; prefer the example of a similar length.
    ordered = sorted(hits, key=lambda h: (-h[1], abs(len(h[0]) - len(text))))
    return [h[0] for h in ordered[:limit]]


def suggest_word(word: str, choices: list[str], cutoff: int = 70) -> str | None:
    """Closest choice to word, or None."""
    hit = process.extractOne(word, choices, scorer=fuzz.ratio, score_cutoff=cutoff)
    return hit[0] if hit else None
