# Persisted scrollback control for the embedded-terminal pane
"""
			STREAM OPTIONS
			==============
Stage B's one new setting: how many lines the embedded pane keeps in its
scrollback, default 2000, persisted to `config.ini [tui] scrollback`. This is
the control the stage-C options pane mounts: a label, one `tui.TextField` and
the round-trip through `tui.config`. It deliberately owns no buttons - the
options pane has a single Close/Revert row, so a per-row pair would both
duplicate it and render as an unclickable ghost.

The field is a real `tui.widgets.TextField`, the same input the args screen
uses. `save()`/`revert()` persist or reload the value.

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
	"""Line-cap field, persisted through `tui.config`; no per-row buttons."""

	def __init__(self, value=None, cap=None, width=FIELD_WIDTH):
		self.field = tui.TextField(
			0, 0, str(scrollback() if value is None else value),
			width=width, validator=_in_range, cap=cap)
		self.saved = None

	def key(self, token):
		"""Feed one key token to the field; Enter commits, Esc cancels."""
		if not self.field.editing:
			if token in ("enter", "space"):
				self.field.begin()
			elif isinstance(token, str) and len(token) == 1 \
					and token.isprintable():
				self.field.begin()
				self.field.value, self.field.cursor = "", 0
				self.field.key(token)
			return None
		self.field.key(token)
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
		self.field.value = self.field._original = str(scrollback())
		self.field.cursor = len(self.field.value)
		self.field.editing = False
		self.field.error = None
		self.saved = None

	@property
	def value(self):
		return int(self.field.value)
