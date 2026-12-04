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

Usage:
	vt = VTScreen(80, 24)
	vt.feed(term.pump())
	vt.blit(canvas, x=0, y=0, width=80, height=24)
"""

import codecs
from collections import defaultdict, deque

import pyte

# Alt-screen private modes, as pyte parses them before shifting.
_ALT_MODES = frozenset((47, 1047, 1049))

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
	def total(self):
		"""Retained lines: the scrollback history followed by the visible grid."""
		return len(self.lines())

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

	def blit(self, canvas, x=0, y=0, width=None, height=None, offset=None):
		"""Paint a grid or history viewport into a Canvas region.

		`offset` is the first retained line to show (None follows the tail of
		the visible grid); both sides are clipped to the target region.
		"""
		screen = self.screen
		width = screen.columns if width is None else width
		height = screen.lines if height is None else height
		height = min(height, max(0, canvas.height - y))
		width = min(width, max(0, canvas.width - x))
		if offset is None:
			rows = [screen.buffer[row] for row in range(min(height, screen.lines))]
		else:
			lines = self.lines()
			start = max(0, min(int(offset), max(0, len(lines) - height)))
			rows = lines[start:start + height]
		for row, line in enumerate(rows):
			for column in range(width):
				cell = line[column]
				canvas.draw_char(x + column, y + row, cell.data, _sgr(cell))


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


def _sgr(cell):
	"""The raw ANSI string for one pyte cell, or None for the default look."""
	codes = []
	fg = _colour(cell.fg, _FG_NAMES, 38)
	bg = _colour(cell.bg, _BG_NAMES, 48)
	if fg:
		codes.append(fg)
	if bg:
		codes.append(bg)
	for flag, code in (("bold", 1), ("italics", 3), ("underscore", 4),
					   ("blink", 5), ("reverse", 7), ("strikethrough", 9)):
		if getattr(cell, flag, False):
			codes.append(str(code))
	if not codes:
		return None
	return "\033[" + ";".join(codes) + "m"


def _colour(name, names, extended):
	if not name or name == "default":
		return None
	if name in names:
		return str(names[name])
	value = str(name).lstrip("#")
	if len(value) != 6 or not all(char in "0123456789abcdefABCDEF" for char in value):
		return None
	red, green, blue = (int(value[at:at + 2], 16) for at in (0, 2, 4))
	return "{};2;{};{};{}".format(extended, red, green, blue)
