# Paged output
"""
			PAGER
			======
`page()` shows long output one screen at a time on a tty (space/enter/n/pgdn
forward, b/p/pgup back, q/ESC exits) and prints everything unchanged when the
stream is not a tty. The interactive loop runs in `keys.raw_mode()` so keys
arrive one at a time (no Enter needed), and both the alternate screen and the
terminal settings are always restored, including on an exception.
"""

import sys

from . import canvas, keys
from .screen import Screen

_FORWARD = ("space", "enter", "n", "pagedown", "down")
_BACK = ("b", "p", "pageup", "up")
_EXIT = ("q", "esc", "ctrl-c")

# Holding a page-turn key must move one page, not replay the whole backlog, so
# repeats of the same direction share one latest-wins group in `keys.drain()`;
# opposite directions stay distinct so a forward/back pair still applies.
_PAGE_GROUPS = {token: "forward" for token in _FORWARD}
_PAGE_GROUPS.update({token: "back" for token in _BACK
					 if token not in _PAGE_GROUPS})


def page(lines, page_size=None, stream=None):
	"""Show `lines`; returns when the reader is done or from a non-tty stream."""
	stream = sys.stdout if stream is None else stream
	lines = [str(line) for line in lines]
	if not _isatty(stream):
		for line in lines:
			stream.write(line + "\n")
		stream.flush()
		return
	size = int(page_size or max(1, canvas.terminal_size(stream)[1] - 1))
	offset = 0
	with Screen(stream) as screen, keys.raw_mode():
		while True:
			screen.clear()
			visible = lines[offset:offset + size]
			stream.write("\n".join(visible) + "\n")
			if offset + size < len(lines):
				stream.write("-- more ({} left) -- ".format(len(lines) - offset - size))
			stream.flush()
			# One frame consumes the whole backlog: every page-turn repeat in it
			# collapses to its latest token, so a held key turns one page and a
			# burst cannot replay after the key is released.
			batch = keys.drain(lambda: keys.read_key(timeout=0),
							   first=keys.read_key(), groups=_PAGE_GROUPS)
			# read_key() returns None only for a timeout or EOF; this blocking
			# read has no timeout, and an unmapped Windows special is dropped
			# inside read_key() and never surfaces. So an empty batch is the
			# reader's EOF - leave instead of indexing into nothing.
			if not batch:
				return
			for key in batch:
				if key in _EXIT:
					return
				if key in _BACK:
					offset = max(0, offset - size)
				elif key in _FORWARD:
					offset += size
				if offset >= len(lines):
					return


def _isatty(stream):
	try:
		return bool(stream.isatty())
	except (AttributeError, ValueError, OSError):
		return False
