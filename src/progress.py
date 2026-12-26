"""Terminal progress bars, for encodes (measured in time) and downloads (measured in bytes)."""
from __future__ import annotations
import shutil
import sys
import time
from typing import TextIO

from probe import format_size


def fmt_clock(secs: float | None) -> str:
    if secs is None or secs < 0:
        return '--:--'
    secs = int(secs)
    m, s = divmod(secs, 60)
    h, m = divmod(m, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def _can_encode(stream: TextIO, text: str) -> bool:
    try:
        text.encode(getattr(stream, 'encoding', None) or 'ascii')
        return True
    except (UnicodeEncodeError, LookupError):
        return False


class ProgressBar:
    """One line that redraws itself.

    On a real terminal: `Encoding [████████░░░░]  63% 00:21/00:33 2.1x ETA 00:11`.
    When output is piped, a plain line every 10% so logs stay readable.
    With no known total: a running clock instead of a bar.
    """

    def __init__(
        self,
        total: float | None = None,
        label: str = 'Encoding',
        unit: str = 'time',
        stream: TextIO | None = None,
        enabled: bool = True,
    ) -> None:
        self.total = total if total and total > 0 else None
        self.label = label
        self.unit = unit
        self.stream = stream or sys.stderr
        self.enabled = enabled
        self.is_tty = bool(getattr(self.stream, 'isatty', lambda: False)())
        self.started = time.monotonic()
        self.current = 0.0
        self.drawn = False
        self.last_draw = 0.0
        self.last_pct_logged = -10
        self.last_width = 0
        self.fill, self.empty = ('█', '░') if _can_encode(self.stream, '█░') else ('#', '-')

    # ------------------------------------------------------------------ #

    def update(self, current: float, rate: str | None = None, eta: float | None = None, extra: str | None = None) -> None:
        self.current = current
        if not self.enabled:
            return
        now = time.monotonic()
        if self.is_tty:
            if now - self.last_draw < 0.1:
                return
            self.last_draw = now
            self._write_line(self._render(rate, eta, extra))
            return
        if self.total:
            pct = int(min(100.0, current / self.total * 100))
            if pct >= self.last_pct_logged + 10:
                self.last_pct_logged = pct - pct % 10
                print(f'{self.label}: {pct}%', file=self.stream, flush=True)

    def finish(self, success: bool = True) -> None:
        if not self.enabled:
            return
        if self.is_tty and self.drawn:
            if success and self.total:
                self.current = self.total
                self.last_draw = 0.0
                self._write_line(self._render(None, 0.0, None))
            self.stream.write('\n')
            self.stream.flush()

    def clear_line(self) -> None:
        """Make room for a message printed mid-bar."""
        if self.enabled and self.is_tty and self.drawn:
            self.stream.write('\r' + ' ' * self.last_width + '\r')
            self.stream.flush()

    # ------------------------------------------------------------------ #

    def _write_line(self, line: str) -> None:
        padding = ' ' * max(0, self.last_width - len(line))
        self.stream.write('\r' + line + padding)
        self.stream.flush()
        self.last_width = len(line)
        self.drawn = True

    def _amount(self, value: float) -> str:
        return format_size(value) if self.unit == 'bytes' else fmt_clock(value)

    def _render(self, rate: str | None, eta: float | None, extra: str | None) -> str:
        columns = shutil.get_terminal_size((80, 24)).columns
        if not self.total:
            tail = [self._amount(self.current), rate, extra]
            return f"{self.label}  {'  '.join(t for t in tail if t)}"[:columns - 1]

        fraction = min(1.0, self.current / self.total)
        if eta is None and rate is None and fraction > 0:
            elapsed = time.monotonic() - self.started
            eta = elapsed * (1 - fraction) / fraction
        tail = [
            f'{fraction * 100:3.0f}%',
            f'{self._amount(min(self.current, self.total))}/{self._amount(self.total)}',
        ]
        if rate:
            tail.append(rate)
        if eta is not None and fraction < 1:
            tail.append(f'ETA {fmt_clock(eta)}')
        if extra:
            tail.append(extra)
        text = ' '.join(tail)
        room = columns - len(self.label) - len(text) - 5
        if room < 8:
            # Narrow terminal: the numbers matter more than the label.
            return f'{self.label} {text}'[:columns - 1]
        width = min(room, 40)
        filled = int(width * fraction)
        bar = self.fill * filled + self.empty * (width - filled)
        return f'{self.label} [{bar}] {text}'
