# Persisted scrollback control for the embedded-terminal pane
"""
			STREAM OPTIONS
			==============
Stage B's one new setting: how many lines the embedded pane keeps in its
scrollback, default 2000, persisted to `config.ini [tui] scrollback`. This is
the control the stage-C options pane mounts; it owns its field, its Save/Revert
buttons, its key handling and the round-trip through `tui.config`, so wiring it
in costs one row and no new persistence code.

Field, buttons and label are real `tui.widgets`, so `draw()` renders the same
look as the rest of the options pane. `key()` returns `"save"` or `"revert"` when
a button fires; the caller may also call `save()`/`revert()` directly.

The stored default lives here, not in `tui.config.DEFAULTS`, to keep the
existing colour/table defaults untouched while the value still resolves through
the same reader (`config.get` falls back to `SCROLLBACK_DEFAULT`).
"""

import tui
from tui import config

SCROLLBACK_KEY = "scrollback"
SCROLLBACK_DEFAULT = 2000
SCROLLBACK_MIN = 100
SCROLLBACK_MAX = 100000

LABEL = "Scrollback lines: "
FIELD_WIDTH = 7


def scrollback():
	"""The configured scrollback cap, clamped to the sane range."""
	raw = config.get("tui", SCROLLBACK_KEY, str(SCROLLBACK_DEFAULT))
	try:
		return max(SCROLLBACK_MIN, min(SCROLLBACK_MAX, int(str(raw).strip())))
	except (TypeError, ValueError):
		return SCROLLBACK_DEFAULT


def _in_range(value):
	"""Validator: a non-negative digit string inside the supported range."""
	return value.isdigit() and SCROLLBACK_MIN <= int(value) <= SCROLLBACK_MAX


class ScrollbackControl:
	"""Label + line field + Save/Revert, persisted through `tui.config`."""

	def __init__(self, value=None, cap=None, width=FIELD_WIDTH):
		self.field = tui.TextField(
			0, 0, str(scrollback() if value is None else value),
			width=width, validator=_in_range, cap=cap)
		self.buttons = [
			("save", tui.Button(0, 0, "Save", cap=cap)),
			("revert", tui.Button(0, 0, "Revert", cap=cap)),
		]
		self.selected = 0  # 0 field, 1 Save, 2 Revert
		self.saved = None

	def draw(self, canvas, x, y, focused=False, cap=None):
		"""Paint one options row; returns the buttons' x offsets for hit tests."""
		canvas.draw_text(x, y, LABEL)
		field_x = x + len(LABEL)
		self.field.x, self.field.y = field_x, y
		self.field.draw(canvas, focused and self.selected == 0)
		cursor = field_x + self.field.width + 1
		offsets = []
		for index, (_, button) in enumerate(self.buttons):
			button.x, button.y = cursor, y
			button.draw(canvas, focused and self.selected == index + 1)
			offsets.append(cursor)
			cursor += button.width + 2
		return offsets

	def key(self, token):
		"""Feed one key token; `"save"`/`"revert"` when a button fires."""
		if self.field.editing:
			if token == "enter":
				self.field.commit()
			else:
				self.field.key(token)
			return None
		if token in ("left", "shift-tab"):
			self.selected = (self.selected - 1) % 3
			return None
		if token in ("right", "tab"):
			self.selected = (self.selected + 1) % 3
			return None
		if self.selected == 0:
			if token in ("enter", "space"):
				self.field.begin()
			elif isinstance(token, str) and len(token) == 1 and token.isprintable():
				self.field.begin()
				self.field.value, self.field.cursor = "", 0
				self.field.key(token)
			return None
		if token in ("enter", "space"):
			return "save" if self.selected == 1 else "revert"
		return None

	def save(self):
		"""Persist the current field value; False when invalid or unwritable."""
		# commit() only validates a live draft, so put the field in edit mode
		# first: a direct save() of an out-of-range value must be rejected too.
		self.field.begin()
		if not self.field.commit():
			return False
		self.saved = config.set("tui", SCROLLBACK_KEY, self.field.value)
		return self.saved

	def revert(self):
		"""Drop the draft and reload the value currently on disk."""
		self.field.value = str(scrollback())
		self.field.cursor = len(self.field.value)
		self.field.editing = False
		self.field.error = None
		self.saved = None

	@property
	def value(self):
		return int(self.field.value)
