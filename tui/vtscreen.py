# VT screen adapter: pyte model, alt-screen swap, Canvas blit
"""
			VT SCREEN ADAPTER
			=================
Stage A of the embedded-terminal work: `VTScreen` feeds child bytes into a
pyte screen (main buffer, cursor, SGR state, 2000-line scrollback) and paints
the visible grid into a host `tui.canvas.Canvas` region. pyte is used
unmodified as a dependency (LGPL-3.0, never vendored); the adapter keeps it
swappable behind this module, exactly like `tui.conpty` wraps pywinpty.

Alt-screen probe (pyte 0.8.2, 2026-12-04): `ESC[?1049h` is parsed and the
private mode bit is set, but pyte has no second buffer - writes kept landing on
the main screen, so a full-screen child would smear over the pane. Gappy, so
`_Screen` subclasses `pyte.HistoryScreen` and swaps buffer/cursor/history on
enter (47/1047/1049) and restores them on exit. No scrollback is recorded while
the alternate buffer is active, matching xterm.

Byte input is decoded through one incremental UTF-8 decoder, so a multi-byte
glyph split across two `pump()` chunks still renders. `lines()` exposes the
retained history plus the visible grid, and `blit(..., offset=...)` paints a
line viewport into it, so the launcher pane can tail-follow and scroll back.
`mouse_reporting`/`mouse_sgr` read the child's own `?1000`/`?1002`/`?1003` and
`?1006` modes from the pyte screen, so the host only forwards mouse input to a
child that asked for it. `blit(..., level=...)` degrades a child's truecolor
cells to the nearest 256/16 code on a terminal that cannot show them.

Paint cost is bounded by what the child wrote (#143): `blit(..., only=...)`
takes the grid rows to repaint, so the pane can hand over pyte's dirty-row set
instead of re-emitting every cell, and an SGR string is built once per distinct
cell style instead of once per cell. `total` reads the history length directly,
never a full copy.

Usage:
	vt = VTScreen(80, 24)
	vt.feed(term.pump())
	vt.blit(canvas, x=0, y=0, width=80, height=24)
"""

import codecs
from collections import defaultdict, deque

import pyte

from .color_levels import _sgr as _level_sgr
from . import trace

# Alt-screen private modes, as pyte parses them before shifting.
_ALT_MODES = frozenset((47, 1047, 1049))

# Private mouse modes: button tracking (1000), button-drag (1002) and any-event
# motion (1003). pyte shifts every private mode left by five bits.
_MOUSE_MODES = frozenset((1000, 1002, 1003))
_SGR_ENCODING = 1006

_FG_NAMES = {
	"black": 30, "red": 31, "green": 32, "brown": 33,
	"blue": 34, "magenta": 35, "cyan": 36, "white": 37,
	"brightblack": 90, "brightred": 91, "brightgreen": 92,
	"brightbrown": 93, "brightblue": 94, "brightmagenta": 95,
	"bfightmagenta": 95, "brightcyan": 96, "brightwhite": 97,
}
_BG_NAMES = {name: code + 10 for name, code in _FG_NAMES.items()}


class VTScreen:
	"""A pyte screen fed raw child bytes, sized for the host pane."""

	def __init__(self, columns=80, lines=24, scrollback=2000):
		self.screen = _Screen(columns, lines, scrollback)
		self.stream = pyte.Stream(self.screen)
		self._decoder = codecs.getincrementaldecoder("utf-8")("replace")

	def feed(self, data):
		"""Consume one chunk of child output (bytes or text)."""
		if isinstance(data, bytes):
			data = self._decoder.decode(data)
		if data:
			self.stream.feed(data)

	def resize(self, columns, lines):
		self.screen.resize(lines, columns)

	@property
	def alt(self):
		"""True while the child is on the alternate screen."""
		return self.screen.alt

	@property
	def mouse_reporting(self):
		"""True when the child asked its terminal for mouse events."""
		modes = self.screen.mode
		return any((mode << 5) in modes for mode in _MOUSE_MODES)

	@property
	def mouse_sgr(self):
		"""True when the child wants mouse events in SGR encoding (`?1006`)."""
		return self.mouse_reporting and (_SGR_ENCODING << 5) in self.screen.mode

	@property
	def total(self):
		"""Retained lines: the scrollback history followed by the visible grid."""
		screen = self.screen
		return len(screen.history.top) + screen.lines

	def lines(self):
		"""Every retained line, oldest first, then the visible grid rows."""
		screen = self.screen
		return list(screen.history.top) + [screen.buffer[row]
										   for row in range(screen.lines)]

	@property
	def cursor(self):
		"""(column, line) of the child's visible cursor, or None."""
		cursor = self.screen.cursor
		if getattr(cursor, "hidden", True):
			return None
		return cursor.x, cursor.y

	def blit(self, canvas, x=0, y=0, width=None, height=None, offset=None,
			 level="true", only=None):
		"""Paint a grid or history viewport into a Canvas region.

		`offset` is the first retained line to show (None follows the tail of
		the visible grid); both sides are clipped to the target region. `level`
		is the host colour level: a child's truecolor cell degrades to the
		nearest 256/16 code when the terminal cannot show it. `only` limits the
		paint to those visible-grid rows (pyte's dirty rows), so an unchanged
		row costs nothing.
		"""
		screen = self.screen
		width = screen.columns if width is None else width
		height = screen.lines if height is None else height
		height = min(height, max(0, canvas.height - y))
		width = min(width, max(0, canvas.width - x))
		history = screen.history.top
		history_len = len(history)
		if offset is None:
			indexes = range(min(height, screen.lines))
		else:
			total = history_len + screen.lines
			start = max(0, min(int(offset), max(0, total - height)))
			indexes = range(start, min(start + height, total))
		painted = 0
		for position, index in enumerate(indexes):
			row = index if offset is None else index - history_len
			if row < 0:
				line = history[index]
			else:
				if only is not None and row not in only:
					continue
				line = screen.buffer[row]
			for column in range(width):
				cell = line[column]
				canvas.draw_char(x + column, y + position, cell.data,
								 _sgr(cell, level))
			painted += 1
		if trace.enabled():
			trace.log("blit", x=x, y=y, width=width, height=height,
					  offset=offset, only=None if only is None else len(only),
					  rows=painted, cells=painted * width)


class _Screen(pyte.HistoryScreen):
	"""HistoryScreen plus the alternate buffer pyte 0.8.2 does not provide."""

	def __init__(self, columns, lines, scrollback):
		super().__init__(columns, lines, history=scrollback, ratio=0.5)
		self.alt = False
		self._scrollback = scrollback
		self._main = None

	def set_mode(self, *modes, **kwargs):
		super().set_mode(*modes, **kwargs)
		if kwargs.get("private") and _ALT_MODES.intersection(modes):
			self._switch_alt(True)

	def reset_mode(self, *modes, **kwargs):
		super().reset_mode(*modes, **kwargs)
		if kwargs.get("private") and _ALT_MODES.intersection(modes):
			self._switch_alt(False)

	def _switch_alt(self, enter):
		if enter == self.alt:
			return
		self.alt = enter
		if enter:
			self._main = (self.buffer, self.cursor, self.history, self.margins)
			self.buffer = defaultdict(self.buffer.default_factory)
			self.cursor = type(self.cursor)(0, 0)
			self.history = pyte.screens.History(
				deque(maxlen=0), deque(maxlen=0), 0.5, 0, 0)
			self.margins = None
			self.dirty.update(range(self.lines))
			return
		self.buffer, self.cursor, self.history, self.margins = self._main
		self._main = None
		self.dirty.update(range(self.lines))


_SGR_CACHE_MAX = 4096
_SGR_CACHE = {}
_SGR_MISSING = object()


def _sgr(cell, level="true"):
	"""The raw ANSI string for one pyte cell, or None for the default look.

	`level` is the host colour level ("true", "256", "16" or "none"); a
	truecolor string resolution degrades to the nearest code at the lower
	levels instead of being emitted into a terminal that cannot parse it.
	Results are cached by cell style, so a frame builds each distinct SGR
	string once instead of once per cell (#143).
	"""
	key = (cell[1:], level)
	value = _SGR_CACHE.get(key, _SGR_MISSING)
	if value is _SGR_MISSING:
		value = _sgr_style(cell, level)
		if len(_SGR_CACHE) < _SGR_CACHE_MAX:
			_SGR_CACHE[key] = value
	return value


def _sgr_style(cell, level):
	if level == "none":
		return None
	parts = []
	fg = _colour(cell.fg, _FG_NAMES, 38, level)
	bg = _colour(cell.bg, _BG_NAMES, 48, level)
	if fg:
		parts.append(fg)
	if bg:
		parts.append(bg)
	attributes = []
	for flag, code in (("bold", 1), ("italics", 3), ("underscore", 4),
					   ("blink", 5), ("reverse", 7), ("strikethrough", 9)):
		if getattr(cell, flag, False):
			attributes.append(str(code))
	if attributes:
		parts.append("\033[" + ";".join(attributes) + "m")
	return "".join(parts) or None


def _colour(name, names, extended, level="true"):
	if not name or name == "default":
		return None
	if name in names:
		return "\033[{}m".format(names[name])
	value = str(name).lstrip("#")
	if len(value) != 6 or not all(char in "0123456789abcdefABCDEF" for char in value):
		return None
	red, green, blue = (int(value[at:at + 2], 16) for at in (0, 2, 4))
	if level == "true":
		return "\033[{};2;{};{};{}m".format(extended, red, green, blue)
	return _level_sgr((red, green, blue), level, background=extended == 48)
