# argparse metadata introspection for the launcher
"""
			ARGUMENT SPECS
			==============
Reads a script's source and returns the arguments it declares through
`argparse.ArgumentParser.add_argument`, in declaration order. The launcher's
args screen builds its rows from this, so a flag is shown with the real dest,
metavar/choices hint and value-vs-boolean behaviour instead of tokens scraped
from the docstring usage line.

The module is parsed with `ast` and never imported: inspecting a script must not
run it or import its dependencies. Only literal calls are honoured; a dynamic
`add_argument(*names, **options)` is skipped rather than guessed at.

Each spec is a dict:
	name		display label, e.g. `-d/--dirs` or `outdir`
	flag		the token the argv uses, e.g. `-d`; empty for positional
	dest		argparse destination
	boolean		True for store_true/store_false/count (no value field)
	hint		metavar/choices/dest for a value field, "" for boolean
	multi		True when the argument accepts several values
"""

import ast
from pathlib import Path

BOOLEAN_ACTIONS = ("store_true", "store_false", "count")


def _literal(node):
	"""The literal value of an AST node, or None when it is computed."""
	try:
		return ast.literal_eval(node)
	except (ValueError, SyntaxError):
		return None


def _keywords(call):
	"""`add_argument` keyword literals, keyed by name; unreadable ones skipped."""
	found = {}
	for keyword in call.keywords:
		if keyword.arg is None:
			continue
		value = _literal(keyword.value)
		if value is not None or keyword.arg in ("action", "nargs", "metavar"):
			found[keyword.arg] = value
	return found


def _strings(call):
	"""Literal string positional arguments (the flags or the dest)."""
	return [value for value in (_literal(arg) for arg in call.args)
			if isinstance(value, str)]


def _hint(metavar, choices, dest, multi):
	"""Placeholder text for a value field: metavar, then choices, then dest."""
	if isinstance(metavar, (list, tuple)):
		metavar = next((item for item in metavar if isinstance(item, str)), None)
	if not isinstance(metavar, str) or not metavar:
		if isinstance(choices, (list, tuple)) and choices:
			metavar = "|".join(str(choice) for choice in choices)
		else:
			metavar = dest
	return metavar + ("..." if multi else "")


def _spec(call):
	"""One `add_argument` call as a spec dict, or None when it has no literal."""
	names = _strings(call)
	if not names:
		return None
	options = _keywords(call)
	flags = [name for name in names if name.startswith("-")]
	dest = options.get("dest")
	if not isinstance(dest, str):
		dest = (flags[-1] if flags else names[0]).lstrip("-").replace("-", "_")
	nargs = options.get("nargs")
	multi = nargs in ("+", "*") or isinstance(nargs, int)
	action = options.get("action")
	boolean = action in BOOLEAN_ACTIONS
	return {
		"name": "/".join(flags) if flags else dest,
		"flag": flags[0] if flags else "",
		"dest": dest,
		"boolean": boolean,
		"hint": "" if boolean else _hint(
			options.get("metavar"), options.get("choices"), dest, multi),
		"multi": multi,
	}


def specs_from_source(source):
	"""Argument specs declared in `source`, in source order; [] when none."""
	specs, seen = [], set()
	for node in ast.walk(ast.parse(source)):
		if not isinstance(node, ast.Call):
			continue
		func = node.func
		if not isinstance(func, ast.Attribute) or func.attr != "add_argument":
			continue
		spec = _spec(node)
		if spec is None or spec["dest"] in seen:
			continue
		seen.add(spec["dest"])
		specs.append(spec)
	return specs


def describe(path):
	"""Specs for the script at `path`; [] when it is unreadable or unparsable."""
	if not path:
		return []
	try:
		source = Path(path).read_text(encoding="utf-8")
	except (OSError, UnicodeDecodeError):
		return []
	try:
		return specs_from_source(source)
	except SyntaxError:
		return []
