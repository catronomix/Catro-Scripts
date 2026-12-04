# Key token -> VT bytes for the embedded child, plus the kill chords
"""
			VT INPUT
			========
Stage B of the embedded-terminal work: the one-way map from the host's key
tokens (`tui.keys`) to the bytes a child on the far side of `tui.conpty`
expects, and the two local kill chords. Everything is a pure function over a
token, so the encoder is testable without a keyboard or a pty.

`encode(token)` returns `bytes` to forward, or the `KILL` sentinel when the
token is one of the chords the pane must handle itself: Ctrl-Pause/Break or
Ctrl-Shift-Q. `KILL` is never a byte string, so a caller that forgets the check
fails loudly instead of killing the child's foreground process by accident.

Ctrl-C is deliberately forwarded (`b"\\x03"`): scripts need to interrupt their
own children the normal way. Only the two approved chords stay local.

Known limit: a terminal cannot report the Shift modifier on Ctrl-Shift-Q - both
`ctrl-q` and the shifted form arrive as `0x11` - so every `ctrl-q` token counts
as the chord. `pause`/`break` are the tokens `tui.keys` emits for the special
key once it maps it (the Windows console reports Pause separately from Break).

Usage:
	from tui import vtinput
	data = vtinput.encode(token)
	if data is vtinput.KILL:
		session.kill_tree()
	elif data:
		session.write(data)
"""

# Returned instead of bytes when the token is a local kill chord.
KILL = object()

# Ctrl-Pause/Break and Ctrl-Shift-Q, in the token spellings either platform
# can produce. `ctrl-q` is included because Shift is not reported (see above).
_KILL = frozenset((
	"ctrl-pause", "pause", "ctrl-break", "break",
	"ctrl-shift-q", "shift-ctrl-q", "ctrl-q", "ctrl-Q",
))

_KEYS = {
	"up": b"\x1b[A", "down": b"\x1b[B", "right": b"\x1b[C", "left": b"\x1b[D",
	"home": b"\x1b[H", "end": b"\x1b[F",
	"pageup": b"\x1b[5~", "pagedown": b"\x1b[6~",
	"insert": b"\x1b[2~", "delete": b"\x1b[3~", "shift-tab": b"\x1b[Z",
	"f1": b"\x1bOP", "f2": b"\x1bOQ", "f3": b"\x1bOR", "f4": b"\x1bOS",
	"f5": b"\x1b[15~", "f6": b"\x1b[17~", "f7": b"\x1b[18~", "f8": b"\x1b[19~",
	"f9": b"\x1b[20~", "f10": b"\x1b[21~", "f11": b"\x1b[23~", "f12": b"\x1b[24~",
	"enter": b"\r", "tab": b"\t", "backspace": b"\x7f", "esc": b"\x1b",
	"space": b" ", "ctrl-space": b"\x00",
}
_KEYS.update({"ctrl-" + chr(code + 96): bytes([code]) for code in range(1, 27)})


def encode(token):
	"""The bytes to send for `token`: `bytes`, `KILL`, or empty for a no-op."""
	if token in _KILL:
		return KILL
	if token in _KEYS:
		return _KEYS[token]
	if isinstance(token, str) and len(token) == 1 and token.isprintable():
		return token.encode("utf-8")
	return b""


def chords():
	"""The token spellings treated as a local kill chord (for key maps/tests)."""
	return frozenset(_KILL)
