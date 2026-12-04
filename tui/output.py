# Captured child output for the embedded pane
"""
			CAPTURED CHILD OUTPUT
			=====================
A child started by the launcher keeps writing to the terminal even when its
output is piped: progress bars redraw with `\r`, TUI scripts move the cursor
with CSI sequences, and spinners erase lines. The embedded pane paints a fixed
cell grid, so this module reduces captured bytes to plain text lines: SGR and
other escape sequences are dropped, tabs expand, CRLF and lone CR break lines,
and trailing blank lines disappear.

Usage:
	lines = tui.output.lines(captured_text)
"""

import re

_SGR = re.compile("\x1b\\[[0-9;?]*[A-Za-z]")
_OSC = re.compile("\x1b\\](?:[^\x07\x1b]|\x1b(?!\\\\))*(?:\x07|\x1b\\\\|$)")
_OTHER = re.compile("\x1b[@-_]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TAB = 4


def lines(raw):
	"""Plain lines from one captured output blob, ready to paint."""
	text = str(raw or "")
	text = _SGR.sub("", text)
	text = _OSC.sub("", text)
	text = _OTHER.sub("", text)
	text = text.replace("\r\n", "\n").replace("\r", "\n")
	out = [line.expandtabs(TAB).rstrip() for line in text.split("\n")]
	while out and not out[-1]:
		out.pop()
	return out
