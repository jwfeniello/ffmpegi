"""Rule table for edit operations beyond trim/convert/resize/compress.

Each rule that matches removes its words from the segment.  Later extractors only
see what's left, which stops "2x speed" being read as a resize, "at 1:30" in a
screenshot being read as a trim, and "remove the audio" as an audio extraction.
"""
from __future__ import annotations
import re
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).parent.parent))

from vocabulary import FLIP_KEYWORDS, CROP_ASPECT_MAP
from models import ClarificationError
from timeparse import _parse_time_expr

# Things a request can point at: "speed it up", "mute the video", "boost this clip".
_OBJ = (
    r'(?:\s+(?:it|this|that|these|them|everything|'
    r'(?:the|this|that|my)\s+(?:video|clip|file|movie|film|audio|sound|music|song|track|volume|whole\s+thing|thing)))?'
)
_AUDIO_WORD = r'(?:audio|sound|volume|music|track)'
_NUM = r'(?P<n>\d+(?:\.\d+)?)'
_TIME = (
    r'(?:\d+:\d+(?::\d+)?(?:\.\d+)?'
    r'|\d+(?:\.\d+)?(?:\s*(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\b)?)'
)
_SECS = r'(?:seconds?|secs?|s)'
_ASPECT_ALT = '|'.join(
    re.escape(k) for k in sorted(CROP_ASPECT_MAP, key=len, reverse=True)
)
_SUB_WORD = r'(?:subtitles?|subs?|srt|vtt|ass|captions?|cc)'
_POS = (
    r'(?:\s+(?:at|in|on|to)?\s*(?:the\s+)?'
    r'(?P<pos>top[\s-]+left|top[\s-]+right|bottom[\s-]+left|bottom[\s-]+right|top|bottom|left|right|center|middle)'
    r'(?:\s+corner)?)?'
)


def _f(m: re.Match, name: str = 'n') -> float:
    return float(m.group(name))


def _time(m: re.Match, name: str) -> float:
    return _parse_time_expr(m.group(name))


def _speed_up(m: re.Match) -> dict:
    d = m.groupdict()
    if d.get('pct'):
        # "by 50%" adds to the speed; "to 150%" sets it.
        if d.get('prep') == 'to':
            return {'speed': float(d['pct']) / 100}
        return {'speed': 1 + float(d['pct']) / 100}
    if d.get('n'):
        return {'speed': float(d['n'])}
    return {'speed': 2.0}


def _slow_down(m: re.Match) -> dict:
    d = m.groupdict()
    if d.get('to_factor'):
        return {'speed': float(d['to_factor'])}
    if d.get('to_pct'):
        return {'speed': float(d['to_pct']) / 100}
    if d.get('pct'):
        return {'speed': max(0.01, 1 - float(d['pct']) / 100)}
    if d.get('n'):
        n = float(d['n'])
        return {'speed': n if n < 1 else 1 / n}
    return {'speed': 0.5}


def _rotate(m: re.Match) -> dict | ClarificationError:
    d = m.groupdict()
    angle = int(d['angle']) if d.get('angle') else 90
    direction = (d.get('dir') or '').replace(' ', '')
    if direction in ('left', 'ccw', 'counterclockwise', 'anticlockwise'):
        angle = -angle
    angle %= 360
    if angle == 0:
        return {}
    if angle not in (90, 180, 270):
        return ClarificationError(
            reason=f"I can only rotate in 90 degree steps, not {angle}.",
            code='rotate_angle_unsupported',
            options=['rotate 90 degrees', 'rotate 180 degrees', 'rotate 270 degrees'],
            source=m.group(0).strip(),
        )
    return {'rotate': angle}


def _volume_db(m: re.Match) -> dict:
    db = _f(m)
    down = re.search(r'\b(?:lower|reduce|decrease|drop|minus|down|quieter|cut|attenuate)\b|-', m.group(0))
    return {'volume_db': -db if down else db}


def _volume_pct(m: re.Match) -> dict:
    pct = _f(m)
    text = m.group(0)
    if re.search(r'\b(?:lower|reduce|decrease|drop|cut|down)\b', text):
        return {'volume': max(0.0, 1 - pct / 100)}
    if re.search(r'\b(?:boost|raise|increase|up|by)\b', text):
        return {'volume': 1 + pct / 100}
    return {'volume': pct / 100}


def _bitrate(m: re.Match) -> dict:
    n = _f(m)
    unit = (m.group('unit') or 'k').lower()
    return {'video_bitrate_kbps': int(n * 1000 if unit.startswith('m') else n)}


def _bare_bitrate(m: re.Match) -> dict:
    n = int(_f(m))
    if n in (32, 48, 64, 96, 128, 160, 192, 224, 256, 320):
        return {'audio_bitrate_kbps': n}
    return {'video_bitrate_kbps': n}


def _fade_seconds(m: re.Match, default: float = 1.0) -> float:
    n = m.groupdict().get('n') or m.groupdict().get('n2')
    return float(n) if n else default


def _pad(m: re.Match) -> dict:
    return {'pad_aspect': CROP_ASPECT_MAP[m.group('aspect')]}


def _edge_crop(m: re.Match) -> dict:
    n, edge = int(_f(m)), m.group('edge')
    if edge in ('sides', 'edges'):
        return {'crop_edges': {'left': n, 'right': n}}
    return {'crop_edges': {edge: n}}


def _screenshot(m: re.Match) -> dict:
    fields: dict = {'screenshot': True}
    d = m.groupdict()
    if d.get('at'):
        fields['screenshot_at'] = _parse_time_expr(d['at'])
    which = d.get('which')
    if which == 'first':
        fields['screenshot_at'] = 0.0
    elif which in ('last', 'final'):
        fields['screenshot_at'] = -1.0  # resolved against the duration by the builder
    return fields


def _compose_flag(*names: str) -> Callable[[re.Match], dict]:
    return lambda m: {n: True for n in names}


def _set(**fields) -> Callable[[re.Match], dict]:
    return lambda m: dict(fields)


# (pattern, handler, also_in_download_mode)
_RULES: list[tuple[re.Pattern, Callable, bool]] = []


def _rule(pattern: str, handler: Callable, download: bool = True) -> None:
    _RULES.append((re.compile(pattern, re.IGNORECASE), handler, download))


# ---------------------------------------------------------------------------
# Metadata and info (downloads use "with metadata" for yt-dlp)
# ---------------------------------------------------------------------------
_rule(r'\b(?:remove|strip|delete|clear|wipe|scrub|drop)\s+(?:all\s+|the\s+|any\s+)?(?:metadata|exif|tags)\b',
      _set(strip_metadata=True), download=False)
_rule(r'\b(?:(?:show|get|give|print|display|see|tell)(?:\s+me)?\s+)?(?:the\s+|file\s+|video\s+|some\s+)*'
      r'(?:info|information|details|stats|specs|properties|metadata|probe|ffprobe)\b(?:\s+(?:about|for|on|of)'
      + _OBJ + r')?', _set(show_info=True), download=False)
_rule(r'\bwhat\s+(?:is|are)\s+(?:the\s+|its\s+)?(?:resolution|duration|length|codecs?|bit\s*rate|format|fps|frame\s*rate|size)\b'
      r'(?:\s+of' + _OBJ + r')?', _set(show_info=True), download=False)
_rule(r'\bhow\s+long\s+is' + _OBJ + r'\b', _set(show_info=True), download=False)

# ---------------------------------------------------------------------------
# Subtitles
# ---------------------------------------------------------------------------
_rule(r'\b(?:remove|strip|drop|delete|no|without)\s+(?:the\s+|all\s+|any\s+)?' + _SUB_WORD + r'\b',
      _set(subtitle_mode='remove'), download=False)
_rule(r'\b(?:extract|rip|pull|get|grab|save|export|dump)\s+(?:out\s+)?(?:the\s+|all\s+|any\s+)?'
      r'(?P<kind>' + _SUB_WORD + r')(?:\s+(?:file|track))?\b',
      lambda m: {'subtitle_mode': 'extract',
                 **({'subtitle_format': m.group('kind')} if m.group('kind') in ('vtt', 'ass') else {})},
      download=False)
_rule(r'\b(?:embed|mux|attach|include|soft\s*-?\s*sub)\s+(?:in\s+)?(?:the\s+|these\s+|my\s+|soft\s+)*' + _SUB_WORD
      + r'\b(?:\s+file)?|\bsoft\s+' + _SUB_WORD + r'\b',
      _set(subtitle_mode='embed'), download=False)
_rule(r'\b(?:burn|hardcode|hard\s*-?\s*code|hard\s*-?\s*sub|bake|add|put|stick|overlay|show)\s+(?:in\s+)?(?:on\s+)?'
      r'(?:the\s+|these\s+|my\s+|some\s+)*' + _SUB_WORD + r'\b(?:\s+file)?(?:\s+(?:in|on|to|onto)\b)?',
      _set(subtitle_mode='burn'), download=False)
_rule(r'\b(?:burn|hardcode)\s+(?:it\s+)?in\b', _set(subtitle_mode='burn'), download=False)

# ---------------------------------------------------------------------------
# Overlays
# ---------------------------------------------------------------------------
_rule(r'\b(?:(?:add|put|place|stick|overlay|stamp|with)\s+)?(?:a\s+|an\s+|the\s+|my\s+)?(?:watermark|logo)\b(?:\s+(?:on|to|onto)' + _OBJ + r')?' + _POS,
      lambda m: {'watermark': True, **({'overlay_pos': re.sub(r'[\s-]+', ' ', m.group('pos')).replace('middle', 'center')}
                                       if m.group('pos') else {})},
      download=False)

# ---------------------------------------------------------------------------
# Audio tracks from another file
# ---------------------------------------------------------------------------
_rule(r'\b(?:replace|swap|change|switch)(?:\s+out)?\s+(?:the\s+)?' + _AUDIO_WORD + r'\b(?:\s+(?:with|for|to))?',
      _set(audio_mode='replace'), download=False)
_rule(r'\b(?:add|put|lay|overlay|mix\s+in|play)\s+(?:some\s+|the\s+|a\s+|my\s+)?(?:background\s+)?'
      r'(?:music|audio|song|soundtrack|sound\s*track|track)\b(?:\s+(?:over|under|to|on)' + _OBJ + r')?',
      _set(audio_mode='mix'), download=False)

# ---------------------------------------------------------------------------
# Silence, colour words with "muted" in them, then mute
# ---------------------------------------------------------------------------
_rule(r'\b(?:remove|cut|trim|delete|strip|drop|skip|get\s+rid\s+of)\s+(?:out\s+)?(?:the\s+|all\s+|any\s+)?(?:silence|silent\s+parts?|quiet\s+parts?|dead\s+air)\b',
      _set(trim_silence=True))
_rule(r'\b(?:less\s+saturated?|desaturated?|less\s+saturation|muted\s+colors?|less\s+colorful|less\s+vibrant)\b' + _OBJ,
      _set(saturation=0.6))
_rule(r'\b(?:(?:remove|delete|drop|kill|cut|ditch|lose|get\s+rid\s+of|take\s+(?:out|off)|turn\s+off)\s+(?:the\s+|all\s+|any\s+)?(?:audio|sound)(?:\s+track)?'
      r'|(?:with\s+)?no\s+(?:audio|sound)|without\s+(?:the\s+|any\s+)?(?:audio|sound)'
      r'|mute(?:d)?(?:\s+it)?|silent|silence\s+it)\b' + _OBJ,
      _set(mute=True))

# ---------------------------------------------------------------------------
# Volume
# ---------------------------------------------------------------------------
_rule(r'(?:\b(?:lower|reduce|decrease|drop|down|cut|attenuate|boost|raise|increase|up|turn\s+(?:it|the\s+' + _AUDIO_WORD + r')\s+(?:up|down)|volume|gain|audio|sound)\s+)*'
      r'(?:(?:by|to)\s+)?(?:(?:minus|plus)\s*|[-+])?' + _NUM + r'\s*(?:db|decibels?)\b(?:\s+(?:quieter|louder))?',
      _volume_db)
_rule(r'\bminus\s*' + _NUM + r'\s*db\b', _volume_db)
_rule(r'\b(?:(?:lower|reduce|decrease|drop|cut|boost|raise|increase|turn\s+up|turn\s+down)\s+)?(?:the\s+)?(?:volume|audio|sound|gain)(?:\s+(?:up|down))?\s+(?:by\s+|to\s+|at\s+)?' + _NUM + r'\s*(?:%|percent)',
      _volume_pct)
_rule(r'\b(?:double|twice)\s+(?:the\s+)?' + _AUDIO_WORD + r'\b', _set(volume=2.0))
_rule(r'\b(?:halve|half)\s+(?:the\s+)?' + _AUDIO_WORD + r'\b', _set(volume=0.5))
_rule(r'\b(?:make\s+)?(?:(?:it|the\s+' + _AUDIO_WORD + r'|the\s+video)\s+)?(?:louder)\b'
      r'|\b(?:turn|crank|pump)\s+(?:it|the\s+' + _AUDIO_WORD + r')\s+up\b|\b(?:turn|crank|pump)\s+up\s+(?:the\s+)?' + _AUDIO_WORD + r'\b'
      r'|\b(?:boost|raise|increase|amplify)\s+(?:the\s+)?' + _AUDIO_WORD + r'\b|\bvolume\s+up\b|\bamplify\b',
      _set(volume=1.5))
_rule(r'\b(?:make\s+)?(?:(?:it|the\s+' + _AUDIO_WORD + r'|the\s+video)\s+)?(?:quieter|softer)\b'
      r'|\bturn\s+(?:it|the\s+' + _AUDIO_WORD + r')\s+down\b|\bturn\s+down\s+(?:the\s+)?' + _AUDIO_WORD + r'\b'
      r'|\b(?:lower|reduce|decrease)\s+(?:the\s+)?' + _AUDIO_WORD + r'\b|\bvolume\s+down\b',
      _set(volume=0.5))
_rule(r'\b(?:normalize|loudnorm|even\s+out|level(?:\s+out)?|balance)\b(?:\s+(?:the\s+)?' + _AUDIO_WORD + r'\b)?(?:\s+levels?)?' + _OBJ
      + r'|\bfix\s+(?:the\s+)?(?:volume|loudness)\b',
      _set(normalize_audio=True))
_rule(r'\b(?:delay|offset|shift|sync|push\s+back)\s+(?:the\s+)?(?:audio|sound)\s+(?:by\s+)?' + _NUM + r'\s*(?P<unit>ms|milliseconds?|' + _SECS + r')\b',
      lambda m: {'audio_delay': _f(m) / 1000 if m.group('unit').startswith('m') else _f(m)})
_rule(r'\b(?:advance|hasten|pull\s+forward|move\s+up)\s+(?:the\s+)?(?:audio|sound)\s+(?:by\s+)?' + _NUM + r'\s*(?P<unit>ms|milliseconds?|' + _SECS + r')\b',
      lambda m: {'audio_delay': -(_f(m) / 1000 if m.group('unit').startswith('m') else _f(m))})
_rule(r'\bmono\b', _set(audio_channels=1))
_rule(r'\bstereo\b', _set(audio_channels=2))
_rule(r'\b(?P<n>44\.1|48|96|22\.05)\s*khz\b', lambda m: {'audio_sample_rate': int(_f(m) * 1000)})
_rule(r'\b(?P<n>8000|16000|22050|44100|48000|96000)\s*hz\b', lambda m: {'audio_sample_rate': int(_f(m))})
_rule(r'\baudio\s+(?:bit\s*rate\s+)?(?:of\s+|to\s+|at\s+)?' + _NUM + r'\s*k(?:bps|b/s|bits?)?\b', lambda m: {'audio_bitrate_kbps': int(_f(m))})
_rule(r'\b' + _NUM + r'\s*k(?:bps|b/s|bits?)?\s+audio\b', lambda m: {'audio_bitrate_kbps': int(_f(m))})

# ---------------------------------------------------------------------------
# Speed (before resize's bare "2x" and "half")
# ---------------------------------------------------------------------------
_rule(r'\bsuper\s+slow[\s-]*mo(?:tion)?\b', _set(speed=0.25))
_rule(r'\b(?:slowmo|slomo|slow[\s-]*mo(?:tion)?|slo[\s-]*mo)\b', _set(speed=0.5))
_rule(r'\btime[\s-]*lapse\b', _set(speed=10.0))
_rule(r'\bspeed' + _OBJ + r'\s+up' + _OBJ + r'(?:\s+(?P<prep>by|to))?(?:\s+a\s+factor\s+of)?'
      r'(?:\s+(?:(?P<pct>\d+(?:\.\d+)?)\s*(?:%|percent)|' + _NUM + r'\s*(?:x|times)?))?',
      _speed_up)
_rule(r'\bsped\s+up\b(?:\s+' + _NUM + r'\s*(?:x|times))?', _speed_up)
_rule(r'\bslow' + _OBJ + r'\s+down' + _OBJ
      + r'(?:\s+to\s+(?P<to_factor>\d+(?:\.\d+)?)\s*x\b|\s+to\s+(?P<to_pct>\d+(?:\.\d+)?)\s*(?:%|percent)|\s+by\s+(?P<pct>\d+(?:\.\d+)?)\s*(?:%|percent)'
      r'|(?:\s+by)?\s+' + _NUM + r'\s*(?:x|times)\b|\s+by\s+half)?(?:\s+to\s+half\s+speed)?',
      _slow_down)
_rule(r'\b(?P<n>\d+(?:\.\d+)?)\s*(?:x|times)\s+(?:slower|less\s+fast)\b', lambda m: {'speed': 1 / _f(m)})
_rule(r'\b(?P<n>\d+(?:\.\d+)?)\s*(?:x|times)\s+(?:the\s+)?(?:speed|faster|as\s+fast|fast|quicker|playback)\b', lambda m: {'speed': _f(m)})
_rule(r'\b(?:at|to|set)\s+(?P<n>\d+(?:\.\d+)?)\s*x\s+speed\b', lambda m: {'speed': _f(m)})
_rule(r'\b(?P<n>\d+(?:\.\d+)?)\s*(?:%|percent)\s+(?:of\s+(?:the\s+)?(?:original\s+)?)?speed\b', lambda m: {'speed': _f(m) / 100})
_rule(r'\b(?:playback\s+)?speed\s+(?:to\s+|at\s+|of\s+)?(?P<n>\d+(?:\.\d+)?)\s*(?:%|percent)', lambda m: {'speed': _f(m) / 100})
_rule(r'\b(?:playback\s+)?speed\s+(?:to\s+|at\s+|of\s+)?(?P<n>\d+(?:\.\d+)?)\s*x?\b', lambda m: {'speed': _f(m)})
_rule(r'\bhalf(?:\s+the)?\s+speed\b|\bhalf\s+as\s+fast\b|\bhalve\s+the\s+speed\b', _set(speed=0.5))
_rule(r'\bquarter(?:\s+the)?\s+speed\b', _set(speed=0.25))
_rule(r'\b(?:double|twice)(?:\s+the)?\s+speed\b|\btwice\s+as\s+fast\b', _set(speed=2.0))
_rule(r'\b(?:triple|three\s+times)(?:\s+the)?\s+speed\b|\bthree\s+times\s+as\s+fast\b', _set(speed=3.0))
_rule(r'\b(?:make\s+)?(?:it\s+)?faster\b', _set(speed=1.5))
_rule(r'\b(?:make\s+)?(?:it\s+)?slower\b', _set(speed=0.75))
_rule(r'\b(?:reverse[ds]?|backwards?|in\s+reverse|play(?:ing)?' + _OBJ + r'\s+backwards?)\b' + _OBJ, _set(reverse=True))

# ---------------------------------------------------------------------------
# Rotate / flip
# ---------------------------------------------------------------------------
_DIR = r'(?P<dir>clockwise|counter\s*-?\s*clockwise|anti\s*-?\s*clockwise|ccw|cw|left|right)'
_rule(r'\b(?:rotate[d]?|turn|spin)' + _OBJ + r'\s+(?:by\s+)?upside[\s-]+down\b|\bupside[\s-]+down\b', _set(rotate=180))
_rule(r'\brotate[d]?' + _OBJ + r'(?:\s+by)?(?:\s+(?P<angle>\d+))?(?:\s*(?:degrees?|deg|°))?(?:\s+(?:to\s+the\s+)?' + _DIR + r')?\b', _rotate)
_rule(r'\b(?:turn|spin)' + _OBJ + r'(?:\s+by)?\s+(?P<angle>\d+)\s*(?:degrees?|deg|°)?(?:\s+(?:to\s+the\s+)?' + _DIR + r')?\b', _rotate)
_rule(r'\b(?:turn|spin)' + _OBJ + r'\s+(?:to\s+the\s+)?' + _DIR + r'\b', _rotate)
_rule(r'\b(?P<angle>90|180|270)\s*(?:degrees?|deg|°)(?:\s+(?:to\s+the\s+)?' + _DIR + r')?\b', _rotate)
_rule(FLIP_KEYWORDS['vertical_always'], _set(flip_v=True))
_rule(FLIP_KEYWORDS['vertical_upside_down'], _set(flip_v=True))
_rule(FLIP_KEYWORDS['horizontal'], _set(flip_h=True))
_rule(r'\bflip' + _OBJ + r'\b', _set(flip_h=True))

# ---------------------------------------------------------------------------
# Stills and GIFs
# ---------------------------------------------------------------------------
_rule(r'\b(?:(?:extract|save|get|grab|export|dump|pull|make)\s+)?(?:a\s+)?(?:frames?|screenshots?|stills?|images?|pictures?|pics?|thumbnails?)\s+every\s+'
      + _NUM + r'\s*(?P<unit>seconds?|secs?|s|minutes?|mins?|m|hours?|h)?\b',
      lambda m: {'frames_every': _parse_time_expr(f"{m.group('n')} {m.group('unit') or 'seconds'}")}, download=False)
_rule(r'\bevery\s+' + _NUM + r'\s*(?P<unit>seconds?|secs?|s|minutes?|mins?|m)\b\s+(?:a\s+)?(?:frames?|screenshots?|stills?|images?)\b',
      lambda m: {'frames_every': _parse_time_expr(f"{m.group('n')} {m.group('unit')}")}, download=False)
_rule(r'\b(?:(?:extract|save|get|grab|export|dump|pull)\s+)?(?:all\s+(?:the\s+|of\s+the\s+)?frames|every\s+frame|each\s+frame)\b',
      _set(frames_every=0.0), download=False)
_rule(r'\b(?:(?:take|grab|get|make|save|capture|extract|pull|export)\s+)?(?:a\s+|an\s+|the\s+|one\s+)?(?:(?P<which>first|last|final)\s+frame|(?:screen\s*shot|screen\s*grab|snapshot|snap|thumbnail|still(?:\s+image|\s+frame)?))\b'
      r'(?:\s+(?:at|from|of|@)\s+(?P<at>' + _TIME + r'))?',
      _screenshot, download=False)
_rule(r'\b(?:take|grab|get|make|save|capture|extract|pull|export)\s+(?:a\s+|an\s+|the\s+|one\s+|single\s+)*(?:(?P<which>first|last|final)\s+)?(?:frame|picture|photo|image|pic)\b'
      r'(?:\s+(?:at|from|of|@)\s+(?P<at>' + _TIME + r'))?',
      _screenshot, download=False)
_rule(r'\b(?:make\s+(?:it\s+)?|turn\s+(?:it\s+)?into\s+|convert\s+(?:it\s+)?(?:to|into)\s+|save\s+as\s+|export\s+as\s+|to\s+|as\s+|into\s+)?'
      r'(?:a\s+|an\s+)?(?:animated\s+)?gif\b', _set(make_gif=True), download=False)
_rule(r'\b(?:as\s+|to\s+|in\s+|into\s+)?(?:a\s+|an\s+)?(?P<fmt>png|jpe?g|webp|bmp|tiff?)\b(?:\s+file)?',
      lambda m: {'image_format': 'jpg' if m.group('fmt').startswith('j') else m.group('fmt')}, download=False)

# ---------------------------------------------------------------------------
# Split / loop / delete (before trim and the resize word "half")
# ---------------------------------------------------------------------------
_PARTS = r'(?:parts?|pieces?|segments?|clips?|chunks?|sections?|files?|videos?)'
_rule(r'\b(?:split|chop|cut|divide|slice|break)(?:\s+up)?' + _OBJ + r'(?:\s+up)?\s+(?:in|into)\s+(?:equal\s+)?' + _NUM + r'\s*(?:equal\s+)?' + _PARTS + r'\b',
      lambda m: {'split_parts': int(_f(m))}, download=False)
_rule(r'\b(?:split|chop|cut|divide|slice|break)(?:\s+up)?' + _OBJ + r'\s+(?:in|into)\s+(?:half|two)\b',
      _set(split_parts=2), download=False)
_rule(r'\b(?:split|chop|cut|divide|slice|break)(?:\s+up)?' + _OBJ + r'(?:\s+up)?\s+(?:into\s+\w+\s+)?every\s+' + _NUM + r'\s*(?P<unit>seconds?|secs?|s|minutes?|mins?|m|hours?|h)\b',
      lambda m: {'split_seconds': _parse_time_expr(f"{m.group('n')} {m.group('unit')}")}, download=False)
_rule(r'\b(?:split|chop|cut|divide|slice|break)(?:\s+up)?' + _OBJ + r'\s+(?:in|into)\s+' + _NUM + r'[\s-]*(?P<unit>seconds?|secs?|s|minutes?|mins?|m|hours?|h)\b[\s-]*' + _PARTS + r'\b',
      lambda m: {'split_seconds': _parse_time_expr(f"{m.group('n')} {m.group('unit')}")}, download=False)
_rule(r'\b(?:loop|repeat)' + _OBJ + r'\s+(?:for|until)\s+(?P<dur>' + _TIME + r')',
      lambda m: {'loop_duration': _time(m, 'dur')}, download=False)
_rule(r'\b(?:loop|repeat)' + _OBJ + r'\s+' + _NUM + r'\s*(?:x|times)?\b', lambda m: {'loop_count': int(_f(m))}, download=False)
_rule(r'\bplay' + _OBJ + r'\s+' + _NUM + r'\s*(?:x|times)\b', lambda m: {'loop_count': int(_f(m))}, download=False)
_rule(r'\b(?:loop|repeat)' + _OBJ + r'\s+(?:twice)\b', _set(loop_count=2), download=False)
_rule(r'\b(?:loop|repeat)' + _OBJ + r'\b', _set(loop_count=2), download=False)
_rule(r'\b(?:cut\s+out|remove|delete|take\s+out|get\s+rid\s+of|snip\s+out|drop|exclude|lose|ditch)\s+'
      r'(?:the\s+)?(?:part\s+|section\s+|bit\s+|segment\s+|portion\s+)?(?:from\s+|between\s+)?'
      r'(?P<a>' + _TIME + r')\s*(?:to|through|thru|until|till|and|-|—)\s*(?P<b>' + _TIME + r')',
      lambda m: {'delete_ranges': [(_time(m, 'a'), _time(m, 'b'))]}, download=False)

# ---------------------------------------------------------------------------
# Framing (before crop, which treats any aspect ratio as a crop)
# ---------------------------------------------------------------------------
_rule(r'\b(?:pad|letterbox|pillarbox|add\s+(?:black\s+)?bars)' + _OBJ + r'(?:\s+to\s+make\s+it|\s+to|\s+for|\s+into|\s+as)?\s+(?:a\s+)?(?P<aspect>' + _ASPECT_ALT + r')\b',
      _pad, download=False)
_rule(r'\b(?:fit|make\s+it\s+fit)' + _OBJ + r'\s+(?:in|into|to)\s+(?:a\s+)?(?P<aspect>' + _ASPECT_ALT + r')\b(?:\s+with\s+(?:black\s+)?bars)?',
      _pad, download=False)
_rule(r'\b(?:remove|crop|cut|delete)\s+(?:out\s+|off\s+)?(?:the\s+)?(?:black\s+bars?|letterbox(?:ing)?)\b|\bauto[\s-]*crop\b|\bcropdetect\b',
      _set(auto_crop=True), download=False)
_rule(r'\b(?:add\s+(?:black\s+)?bars|letterbox|pillarbox|pad)\b' + _OBJ,
      lambda m: ClarificationError(
          reason="Bars to reach which shape?",
          code='pad_needs_aspect',
          options=[f'{m.group(0).strip()} to {a}' for a in ('16:9', '4:3', '1:1', '9:16')],
          source=m.group(0).strip(),
      ), download=False)
_rule(r'\bcrop\s+(?:off\s+|out\s+)?(?:the\s+)?(?P<edge>top|bottom|left|right)\s+' + _NUM + r'\s*(?:px|pixels?)?\b',
      _edge_crop, download=False)
_rule(r'\bcrop\s+(?:off\s+|out\s+)?' + _NUM + r'\s*(?:px|pixels?)?\s+(?:off|from)\s+(?:the\s+)?(?:each\s+)?(?P<edge>top|bottom|left|right|sides|edges)\b',
      _edge_crop, download=False)
_rule(r'\bstretch(?:ed)?\b', _set(stretch=True), download=False)

# ---------------------------------------------------------------------------
# Picture
# ---------------------------------------------------------------------------
_rule(r'\b(?:make\s+it\s+|convert\s+to\s+|in\s+|to\s+|turn\s+it\s+)?(?:grayscale|gray\s*scale|monochrome|desaturate\s+fully|gr[ae]y)\b' + _OBJ, _set(grayscale=True))
_rule(r'\b(?:make\s+it\s+(?:look\s+)?|add\s+(?:a\s+)?|in\s+|give\s+it\s+(?:a\s+)?)?(?:sepia|vintage|old[\s-]*timey)\b(?:\s+(?:tone|filter|effect|look))?', _set(sepia=True))
_rule(r'\binvert(?:ed)?(?:\s+(?:the\s+)?colou?rs?)?\b' + _OBJ + r'|\b(?:color\s+)?negative\b', _set(invert=True))
_rule(r'\b(?:make\s+it\s+|more\s+)?(?:brighter|brighten(?:\s+it)?|lighter|more\s+brightness|increase\s+(?:the\s+)?brightness|raise\s+(?:the\s+)?brightness|turn\s+up\s+(?:the\s+)?brightness|boost\s+(?:the\s+)?brightness)\b', _set(brightness=0.1))
_rule(r'\b(?:make\s+it\s+)?(?:darker|darken(?:\s+it)?|dimmer|less\s+brightness|lower\s+(?:the\s+)?brightness|reduce\s+(?:the\s+)?brightness|decrease\s+(?:the\s+)?brightness|turn\s+down\s+(?:the\s+)?brightness)\b', _set(brightness=-0.1))
_rule(r'\b(?:add\s+)?(?:(?:more|higher|increase|boost|raise)\s+(?:the\s+)?contrast|contrastier)\b', _set(contrast=1.25))
_rule(r'\b(?:less|lower|reduce|decrease)\s+(?:the\s+)?contrast\b', _set(contrast=0.8))
_rule(r'\b(?:make\s+it\s+)?(?:more\s+(?:saturated?|saturation|vibrant|vivid|colorful)|saturate(?:\s+it)?|boost\s+(?:the\s+)?(?:saturation|colors?)|vibrant|vivid|(?:the\s+)?colors?\s+pop)\b', _set(saturation=1.4))
_rule(r'\bsharpen(?:\s+it)?\b|\b(?:make\s+it\s+)?sharper\b' + _OBJ, _set(sharpen=True))
_rule(r'\b(?:add\s+(?:a\s+)?)?blur(?:ry|red)?(?:\s+it)?\b' + _OBJ, _set(blur=True))
_rule(r'\b(?:remove|reduce|clean(?:\s+up)?|get\s+rid\s+of)\s+(?:the\s+)?(?:background\s+)?(?:(?:audio\s+)?(?:noise|hiss|hum)|the\s+audio)\b(?:\s+from\s+the\s+audio)?',
      _set(denoise='audio'))
_rule(r'\b(?:clean\s+up|denoise)\s+(?:the\s+)?(?:audio|sound)\b', _set(denoise='audio'))
_rule(r'\b(?:denoise|noise\s+reduction|remove\s+(?:the\s+)?grain|reduce\s+(?:the\s+)?grain)\b' + _OBJ, _set(denoise='both'))
_rule(r'\b(?:stabilize|stabilization|deshake|fix\s+(?:the\s+)?shak(?:e|y|iness)|steady|unshake)\b' + _OBJ, _set(stabilize=True))
_rule(r'\bde-?interlace\b' + _OBJ, _set(deinterlace=True))

# Fades
_FADE_LEN = r'(?:\s+(?:for|over|of|lasting)?\s*(?P<n>\d+(?:\.\d+)?)\s*' + _SECS + r'\b)?'
_rule(r'\b(?:(?:with\s+)?(?:a\s+)?)?cross\s*-?\s*fades?\b' + _FADE_LEN + r'|\bwith\s+(?:a\s+)?(?:fade|transition)s?\b(?=\s*(?:between|$))' + _FADE_LEN.replace('(?P<n>', '(?P<n2>'),
      lambda m: {'crossfade': _fade_seconds(m)})
_rule(r'\b(?:add\s+(?:a\s+)?)?fade\s+in\s+out\b' + _FADE_LEN, lambda m: {'fade_in': _fade_seconds(m), 'fade_out': _fade_seconds(m)})
_rule(r'(?:\b(?P<n2>\d+(?:\.\d+)?)\s*' + _SECS + r'\s+)?\b(?:add\s+(?:a\s+)?)?fade[\s-]*in\b' + _FADE_LEN, lambda m: {'fade_in': _fade_seconds(m)})
_rule(r'(?:\b(?P<n2>\d+(?:\.\d+)?)\s*' + _SECS + r'\s+)?\b(?:add\s+(?:a\s+)?)?fade[\s-]*(?:out|to\s+black)\b' + _FADE_LEN, lambda m: {'fade_out': _fade_seconds(m)})

# Frame rate
_rule(r'\b(?P<n>\d+(?:\.\d+)?)\s*(?:fps|frames?\s+per\s+second|frame\s*rate)\b', lambda m: {'fps': _f(m)})
_rule(r'\b(?:set\s+|change\s+|make\s+)?(?:the\s+)?(?:fps|frame\s*rate)\s+(?:to\s+|at\s+|of\s+)?(?P<n>\d+(?:\.\d+)?)\b', lambda m: {'fps': _f(m)})

# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------
_CODECS = [
    (r'h\.?\s*264|x264|avc', 'h264'),
    (r'h\.?\s*265|x265|hevc', 'h265'),
    (r'vp9', 'vp9'),
    (r'av1', 'av1'),
    (r'prores|pro\s+res', 'prores'),
]
for _pat, _name in _CODECS:
    _rule(r'\b(?:(?:using|with|in|to|as|use)\s+)?(?:the\s+)?(?:' + _pat + r')\b(?:\s+(?:codec|encoder|encoding))?',
          _set(video_codec=_name), download=False)

_rule(r'\b(?:video\s+)?bit\s*rate\s+(?:of\s+|to\s+|at\s+)?' + _NUM + r'\s*(?P<unit>k|m|kbps|mbps|kb/s|mb/s)?\b', _bitrate, download=False)
_rule(r'\b' + _NUM + r'\s*(?P<unit>mbps|mb/s)\b(?:\s+(?:video\s+)?bit\s*rate)?', _bitrate, download=False)
_rule(r'\b' + _NUM + r'\s*(?:kbps|kb/s)\s+(?:video\s+)?bit\s*rate\b', lambda m: {'video_bitrate_kbps': int(_f(m))}, download=False)
_rule(r'\b' + _NUM + r'\s*(?:kbps|kb/s)\b', _bare_bitrate, download=False)
_rule(r'\b' + _NUM + r'\s*k\s+bit\s*rate\b', lambda m: _bare_bitrate(m), download=False)
_rule(r'\bat\s+' + _NUM + r'\s*k\b', _bare_bitrate, download=False)
_rule(r'(?<![\w.])(?P<n>32|48|64|96|128|160|192|224|256|320)\s*k\b', _bare_bitrate, download=False)
_rule(r'\bcrf\s*(?P<n>\d{1,2})\b', lambda m: {'crf': int(_f(m))}, download=False)

_LOSSLESS = (
    r'\b(?:without\s+(?:re-?\s*encod\w+|transcoding|losing\s+(?:any\s+)?quality|quality\s+loss)'
    r'|no\s+re-?\s*encod\w+|don\'?t\s+re-?\s*encode|do\s+not\s+re-?\s*encode|stream\s+copy|copy\s+(?:the\s+)?streams?'
    r'|lossless(?:ly)?(?!\s+(?:audio|wave|type)))\b'
)
_rule(_LOSSLESS, _set(stream_copy=True), download=False)
_rule(r'\b(?:remux\w*|re-?package\w*)\b', _set(stream_copy=True), download=False)
_rule(r'\b(?:(?:in|at|with|keep(?:ing)?|maintain(?:ing)?)\s+)?(?:the\s+)?(?:high(?:er|est)?|best|max(?:imum)?|top|good|better|great)\s+quality\b|\bkeep\s+(?:the\s+)?quality\b|\bvisually\s+lossless\b',
      _set(quality='high'), download=False)
_rule(r'\b(?:(?:in|at|with)\s+)?(?:the\s+)?(?:low(?:er|est)?|bad|worst|potato|terrible|crap|poor)\s+quality\b|\bpotato\b',
      _set(quality='low'), download=False)
_rule(r'\b(?:quick\s+encode|fast\s+encode|encode\s+(?:it\s+)?fast|as\s+fast\s+as\s+possible|ultra\s*fast|fast\s+preset|quickly)\b', _set(encoder_speed='fast'))
_rule(r'\b(?:slow\s+encode|encode\s+(?:it\s+)?slowly|slow\s+preset|take\s+your\s+time|best\s+compression)\b', _set(encoder_speed='slow'))

# GPU
_GPU_WORDS = r'(?:\s+(?:gpu|graphics(?:\s+card)?|card|encoder|encoding|hardware|acceleration))*'
_GPU_LEAD = r'\b(?:(?:using|with|on|via|use|through)\s+)?(?:my\s+|the\s+|an?\s+)?'
_rule(_GPU_LEAD + r'(?:nvidia|nvenc|cuda|geforce|rtx|gtx)' + _GPU_WORDS + r'\b', _set(hw_accel='nvidia'))
_rule(_GPU_LEAD + r'(?:amd|radeon|amf)' + _GPU_WORDS + r'\b', _set(hw_accel='amd'))
_rule(_GPU_LEAD + r'(?:intel|quick\s*sync|qsv)' + _GPU_WORDS + r'\b', _set(hw_accel='intel'))
_rule(_GPU_LEAD + r'(?:videotoolbox|apple\s+(?:silicon|gpu|hardware))' + _GPU_WORDS + r'\b', _set(hw_accel='apple'))
_rule(_GPU_LEAD + r'(?:gpu|graphics\s+card|hardware\s+(?:acceleration|encoding|encoder)|hw\s*accel)' + _GPU_WORDS + r'\b', _set(hw_accel='auto'))

# Compression strength and relative size
_rule(r'\b(?:reduce|cut|shrink|compress|lower|drop|decrease)\s+(?:the\s+|its\s+)?(?:file\s*)?(?:size\s+)?(?:by\s+)?(?P<n>\d+(?:\.\d+)?)\s*(?:%|percent)',
      lambda m: {'target_size_pct': max(1.0, 100 - _f(m)), 'compress': True}, download=False)
_rule(r'\b(?P<n>\d+(?:\.\d+)?)\s*(?:%|percent)\s+smaller\b',
      lambda m: {'target_size_pct': max(1.0, 100 - _f(m)), 'compress': True}, download=False)
_rule(r'\b(?:half|halve)\s+(?:the\s+)?file\s*size\b', _set(target_size_pct=50.0, compress=True), download=False)
_rule(r'\b(?:make\s+it\s+)?as\s+(?:small|tiny)\s+as\s+(?:possible|you\s+can|it\s+gets)\b|\b(?:make\s+it\s+)?(?:really|super)\s+small\b',
      _set(compress=True, compress_level='max'), download=False)
_rule(r'\b(?:as\s+much\s+as\s+(?:possible|you\s+can)|heavily|aggressively|a\s+lot|extremely)\b',
      _set(compress_level='max'), download=False)
_rule(r'\b(?:a\s+little(?:\s+bit)?|a\s+bit|slightly|lightly|gently)\b', _set(compress_level='light'), download=False)

# Fit-to-frame record options
_rule(r'\bwith\s+(?:my\s+|the\s+)?(?:mic(?:rophone)?|audio|sound)\b', _set(record_audio=True), download=False)


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _merge_field(fields: dict, key: str, value) -> None:
    if key == 'delete_ranges':
        fields.setdefault(key, []).extend(value)
    elif key == 'crop_edges':
        fields.setdefault(key, {}).update(value)
    else:
        fields[key] = value


def extract_operations(segment: str, download: bool = False) -> tuple[dict, str] | ClarificationError:
    """Pull operations out of a normalized segment.

    Returns (fields, residual), where residual is the segment minus the words used,
    or a ClarificationError.  download=True leaves words yt-dlp's options rely on.
    """
    fields: dict = {}
    residual = segment
    for pattern, handler, in_download in _RULES:
        if download and not in_download:
            continue
        # A rule can match more than once: "remove 1:00-1:10 remove 2:00-2:10".
        for _ in range(4):
            m = pattern.search(residual)
            if not m or not m.group(0).strip():
                break
            result = handler(m)
            if isinstance(result, ClarificationError):
                return result
            for key, value in result.items():
                _merge_field(fields, key, value)
            residual = residual[:m.start()] + ' ' + residual[m.end():]
    return fields, re.sub(r'\s+', ' ', residual).strip()


# Quoted or trailing text is the user's to keep, so it is pulled from the raw request
# before spell-checking and lowercasing can touch it.
_TEXT_RE = re.compile(
    r'\b(?:add|put|write|overlay|draw|stamp|burn)\s+(?:the\s+|some\s+|a\s+)?'
    r'(?:text|title|caption|words?)\s+(?:that\s+says\s+|saying\s+|says\s+|reading\s+|of\s+)?'
    r'(?:"(?P<q>[^"]+)"|\'(?P<q2>[^\']+)\'|(?P<bare>.+?))'
    r'(?P<posclause>\s+(?:at|on|in|to)\s+(?:the\s+)?(?P<pos>top[\s-]+left|top[\s-]+right|bottom[\s-]+left|bottom[\s-]+right|top|bottom|left|right|center|centre|middle)(?:\s+corner)?)?'
    r'(?=\s+(?:and|then)\b|\s*[,;]|\s*$)',
    re.IGNORECASE,
)


def extract_text_overlay(raw: str) -> tuple[dict, str]:
    """Return ({overlay_text, overlay_pos?}, request_without_it), or ({}, raw)."""
    m = _TEXT_RE.search(raw)
    if not m:
        return {}, raw
    text = m.group('q') or m.group('q2') or m.group('bare')
    if not text or not text.strip():
        return {}, raw
    fields: dict = {'overlay_text': text.strip()}
    if m.group('pos'):
        pos = re.sub(r'[\s-]+', ' ', m.group('pos').lower()).replace('middle', 'center').replace('centre', 'center')
        fields['overlay_pos'] = pos
    return fields, (raw[:m.start()] + ' ' + raw[m.end():]).strip()
