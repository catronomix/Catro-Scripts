# Bottom info line: one contextual help line for every pane and state
"""
			BOTTOM INFO LINE
			================
One seam for the single line every full-screen page keeps at the bottom. A pane
does not paint its own hint/footer row any more: it names its state, and this
module owns both the state->help mapping and the row's painting, so the last
row of the frame can never carry two competing hints and the console's exit
line is just another state.

Contexts (`TEXTS`):

	left		the launcher's left menu has the focus
	right		the right pane (item detail or action card) has the focus
	help		the focused item's help page is open
	history		the history pane is open
	options		the options pane is open
	args		the args pane is open, a row selected
	args_edit	the args pane is editing a field
	stream		an embedded child is running
	stream_exited	the child ended; the pane reviews its retained screen
	stream_failed	the child never started; the pane offers "Run in shell"

An unknown context falls back to `left`, so a typo can never blank the line.

The full key map (each context's line is the condensed summary):

	UP/DOWN		move through the active pane or row
	ENTER/SPACE	open a script's args screen, run an action, press a control
	RIGHT		move into the right pane
	LEFT		back out of the right pane (never quits)
	H		toggle the help page for the focused item
	E		edit the backing file in micro/nano/vim (or [tui] editor)
	ESC		back out of a pane, or leave the launcher
	Q		leave the launcher (except while a text field is editing)
	TAB		switch panes, or the next control/field
	UP/DOWN/PgUp/PgDn/HOME/END  scroll the embedded pane after a child exits
	PAUSE/Ctrl-Q	kill the embedded child's tree (a plain Pause kills too,
			because a Windows terminal cannot report Ctrl on that scan code)
"""

from . import caps as cap_module
from .palette import prefix
from .text import pad, truncate

DEFAULT = "ARROWS move  ENTER open  H help  TAB pane  ESC quit"

TEXTS = {
	"left": DEFAULT,
	"right": "LEFT back  ENTER run  H help  TAB pane  Q quit",
	"help": "UP/DOWN scroll  H/ESC close",
	"history": "UP/DOWN pick  ENTER run  LEFT back  Q quit",
	"options": "TAB next  ENTER change  LEFT saves and leaves",
	"args": "UP/DOWN row  TAB edit  ENTER run  LEFT back",
	"args_edit": "ENTER done  ESC cancel  UP/DOWN leave field",
	"stream": "Child has the keys; PAUSE/Ctrl-Pause/Ctrl-Q kills it.",
	"stream_exited": "{}: scroll to review; LEFT or ESC returns.",
	"stream_failed": "ENTER runs in shell; ESC returns.",
}


def help_text(context, *, status=None):
	"""The line for one pane/state; an unknown context falls back to `left`.

	`status` names the finished child's state (`exited`, `killed`) and only
	matters for `stream_exited`; without it the line says DONE.
	"""
	if context == "stream_exited":
		return TEXTS[context].format(str(status or "done").upper())
	return TEXTS.get(context, DEFAULT)


def paint(canvas, context, width, cap, *, y=None, theme=None, status=None):
	"""Paint the bottom row for `context` on `canvas`; default is the last row.

	The row is truncated and padded to `width` so the band covers the line and
	can never wrap, and it carries both halves of the header pair so no cell
	falls back to the terminal's default colours.
	"""
	cap = cap or cap_module.detect()
	text = help_text(context, status=status)
	row = canvas.height - 1 if y is None else int(y)
	if cap.plain:
		canvas.draw_text(0, row, truncate(text, width))
		return
	colour = prefix(fg="header-fg", bg="header-bg", cap=cap, theme=theme)
	canvas.draw_text(0, row, pad(truncate(text, width), width), colour or None)
