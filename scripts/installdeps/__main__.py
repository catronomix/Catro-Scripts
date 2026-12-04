# Install script dependencies
"""
			DEPENDENCY INSTALLER
			====================
This script scans the runtime packages under `scripts/` for third-party
imports, resolves each one through a small reviewed import -> PyPI package
map, and installs the missing ones via pip. Unknown imports are refused, never
guessed: a local module, a relative import or a platform-only stdlib name can
never become a pip target.

Runtime dependencies only by default. `--include-dev` adds `tests/`, and
`--workdir` scans a different tree.

Usage:
	python installdeps.py
	python installdeps.py -workdir /path/to/your/project
	python installdeps.py --list          # show targets, install nothing
	python installdeps.py --dry-run       # resolve, report, install nothing
	python installdeps.py --include-dev   # scan tests/ too
"""

import os
import sys
import ast
import subprocess
import importlib.util
import argparse
import warnings

import tui

from utils.paths import REPO_ROOT

# Reviewed import name -> PyPI distribution. Only these names are installable;
# anything else that is missing locally is reported and skipped, so a generic
# local module (`screen`, `paths`, `table`, ...) can never pull an unrelated
# project off PyPI.
PACKAGE_MAP = {
	"PIL": "Pillow",
	"decord": "decord",
	"piexif": "piexif",
	"pydub": "pydub",
	"rich": "rich",
	"pyte": "pyte",
	"cv2": "opencv-python",
	"sklearn": "scikit-learn",
	"yaml": "PyYAML",
	"bs4": "beautifulsoup4",
	"fitz": "PyMuPDF",
	"wx": "wxPython",
	"pgzero": "pgzero",
	"pytest": "pytest",
}

if os.name == "nt":
	PACKAGE_MAP["curses"] = "windows-curses"
	PACKAGE_MAP["winpty"] = "pywinpty"

# Stdlib modules that exist on one platform only. An import found in a
# conditional branch is not a missing dependency when the scan runs elsewhere.
PLATFORM_MODULES = {
	"fcntl": "posix",
	"termios": "posix",
	"pwd": "posix",
	"grp": "posix",
	"resource": "posix",
	"tty": "posix",
	"readline": "posix",
	"msvcrt": "windows",
	"winreg": "windows",
	"winsound": "windows",
}

# Directories the scanner never descends into, even under an explicit workdir.
EXCLUDED_DIRS = {"__pycache__", ".git", ".devteam", ".pytest_cache"}
SCAN_EXTENSIONS = (".py", ".screensaver")


class _ImportCollector(ast.NodeVisitor):
	"""Collect absolute top-level imports, skipping the noise.

	Relative imports (``node.level > 0``) are members of the scanned package,
	not distributions. Imports guarded by ``if TYPE_CHECKING:`` never execute,
	so they are not runtime dependencies.
	"""

	def __init__(self):
		self.names = set()

	def visit_Import(self, node):
		for alias in node.names:
			self.names.add(alias.name.split(".")[0])

	def visit_ImportFrom(self, node):
		if node.level:
			return
		if node.module:
			self.names.add(node.module.split(".")[0])

	def visit_If(self, node):
		if _is_type_checking(node.test):
			# The else branch runs at runtime; the body does not.
			for statement in node.orelse:
				self.visit(statement)
			return
		self.generic_visit(node)


def _is_type_checking(test):
	return (
		(isinstance(test, ast.Name) and test.id == "TYPE_CHECKING")
		or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")
	)


def _platform():
	return "windows" if os.name == "nt" else "posix"


def is_platform_only(module_name):
	"""True when a stdlib module belongs to a different platform."""
	owner = PLATFORM_MODULES.get(module_name)
	return owner is not None and owner != _platform()


def _module_exists(directory, name):
	return (
		os.path.isfile(os.path.join(directory, name + ".py"))
		or os.path.isdir(os.path.join(directory, name))
	)


def is_local_import(name, filepath):
	"""True when the name resolves to a module or package in the checkout or
	next to the scanned file, so it must never be handed to pip."""
	if _module_exists(REPO_ROOT, name):
		return True
	return _module_exists(os.path.dirname(os.path.abspath(filepath)), name)


def _status_rows(kind, text, cap):
	"""One status row, word-wrapped to the panel interior so the box never
	cuts a styled line (a mid-escape cut would leak colour past the frame)."""
	line = tui.status(kind, text, cap=cap)
	if not cap.width:
		return [line]
	cell = max(1, cap.width - 4)
	if tui.display_width(line) <= cell:
		return [line]
	indent = tui.display_width(tui.status(kind, "", cap=cap)) + 1
	pieces = tui.wrap(text, max(1, cell - indent)) or [""]
	return ([tui.status(kind, pieces[0], cap=cap)]
			+ [" " * indent + piece for piece in pieces[1:]])


def ensure_pip(cap, log):
	# Checks if pip is available and bootstraps it if missing.
	try:
		import pip
	except ImportError:
		log("warn", "Pip not found. Attempting to install pip...")
		try:
			subprocess.check_call([sys.executable, "-m", "ensurepip", "--default-pip"])
		except Exception as e:
			log("error", f"Failed to bootstrap pip: {e}")
			return False
	return True


def get_imports_from_file(filepath, log=None):
	"""Parses a Python file to find its absolute top-level imports."""
	if log is None:
		def log(*_args):
			pass
	imports = set()
	try:
		# utf-8-sig tolerates a BOM some checkout files carry.
		with open(filepath, "r", encoding="utf-8-sig") as f:
			content = f.read()
		# Suppress SyntaxWarning for escape sequences in scanned files (e.g. \d)
		with warnings.catch_warnings():
			warnings.simplefilter("ignore", SyntaxWarning)
			tree = ast.parse(content, filename=filepath)
		collector = _ImportCollector()
		collector.visit(tree)
		imports = collector.names
	except Exception as e:
		log("error", f"Error parsing {filepath}: {e}")
	return imports


def is_module_available(module_name):
	"""Checks if a module or package is currently importable or built-in."""
	clean_name = module_name.replace("-", "_")
	if (
		clean_name in sys.builtin_module_names
		or module_name in sys.builtin_module_names
	):
		return True
	try:
		if importlib.util.find_spec(clean_name) is not None:
			return True
	except (ImportError, AttributeError, ValueError):
		pass

	try:
		return importlib.util.find_spec(module_name) is not None
	except (ImportError, AttributeError, ValueError):
		return False


def classify_imports(import_names, filepath):
	"""Split missing imports into (import, package) installs and unknown names.

	Local modules, platform-only stdlib and already-available modules are
	ignored. A missing name with no reviewed mapping is returned as unknown so
	the caller can refuse it instead of guessing a PyPI project.
	"""
	installs = []
	unknown = []
	for name in sorted(import_names):
		if (
			is_local_import(name, filepath)
			or is_platform_only(name)
			or is_module_available(name)
		):
			continue
		package = PACKAGE_MAP.get(name)
		if package is None:
			unknown.append(name)
		else:
			installs.append((name, package))
	return installs, unknown


def classify_files(imports_by_file):
	"""Classify each file's imports with that file as the local-detection root.

	Carrying the importing path keeps a package-local sibling (`scripts/foo/
	helper.py` imported as `helper`) local instead of reporting it unknown.
	Installs are de-duplicated by package; unknown names are de-duplicated.
	"""
	installs = []
	unknown = set()
	seen = set()
	for file_path, names in imports_by_file.items():
		file_installs, file_unknown = classify_imports(names, file_path)
		for name, package in file_installs:
			if package not in seen:
				seen.add(package)
				installs.append((name, package))
		unknown.update(file_unknown)
	return installs, sorted(unknown)


def _tail(text, limit=5):
	lines = [line for line in (text or "").splitlines() if line.strip()]
	return lines[-limit:]


def install_package(package_name):
	"""Installs one package, capturing pip output.

	Returns ``(True, [])`` on success or ``(False, tail)`` with the last few
	output lines, so a failure stays one summary line plus its tail inside the
	panel instead of dumping raw pip noise.
	"""
	try:
		result = subprocess.run(
			[sys.executable, "-m", "pip", "install", package_name],
			check=True,
			capture_output=True,
			text=True,
		)
		return True, []
	except subprocess.CalledProcessError as e:
		return False, _tail((e.output or "") + "\n" + (e.stderr or ""))
	except Exception as e:
		return False, [str(e)]


def scan_paths(args):
	"""Directories to scan: the runtime scripts by default, plus tests on
	`--include-dev`, or exactly the requested `-workdir`."""
	if args.workdir is not None:
		if args.workdir == ".":
			return [os.getcwd()]
		return [os.path.abspath(args.workdir)]
	paths = [os.path.join(REPO_ROOT, "scripts")]
	if args.include_dev:
		paths.append(os.path.join(REPO_ROOT, "tests"))
	return paths


def _iter_files(root):
	if not os.path.isdir(root):
		return
	for folder, dirnames, filenames in os.walk(root):
		dirnames[:] = [name for name in dirnames if name not in EXCLUDED_DIRS]
		for filename in filenames:
			if filename.lower().endswith(SCAN_EXTENSIONS):
				yield os.path.join(folder, filename)


def collect_imports(paths, exclude=None, log=None):
	"""{file_path: imports} for every scanable file under `paths`.

	`exclude` is one absolute path (the installer itself). Only that file is
	skipped: every other file named `__main__.py` is a package entrypoint and
	must still be scanned.
	"""
	excluded = os.path.abspath(exclude) if exclude else None
	found = {}
	for target_dir in paths:
		for file_path in _iter_files(target_dir):
			if excluded is not None and os.path.abspath(file_path) == excluded:
				continue
			found[file_path] = get_imports_from_file(file_path, log)
	return found


def parse_arguments():
	"""Sets up and processes command-line arguments, handling positional packages gracefully."""
	parser = argparse.ArgumentParser(
		description="Scans Python files for dependencies and/or installs explicitly requested packages."
	)

	# Positional arguments for direct package names (e.g. `python installdeps.py curses requests`)
	parser.add_argument(
		"positional_packages",
		nargs="*",
		metavar="PACKAGE",
		help="Optional list of package or module names to install directly.",
	)

	# Flag options
	parser.add_argument(
		"-p",
		"--packages",
		nargs="+",
		dest="flag_packages",
		metavar="PACKAGE",
		help="Explicit list of package or module names to install.",
	)

	parser.add_argument(
		"-workdir",
		type=str,
		help="Specify a working directory to scan instead of the runtime scripts.",
	)

	parser.add_argument(
		"--skip-scan",
		action="store_true",
		help="Skip directory file scanning when explicit packages are provided.",
	)

	parser.add_argument(
		"--include-dev",
		action="store_true",
		help="Also scan tests/ for dev-only dependencies (e.g. pytest).",
	)

	parser.add_argument(
		"--dry-run",
		action="store_true",
		help="Resolve and report targets, but do not install anything.",
	)

	parser.add_argument(
		"--list",
		dest="list_only",
		action="store_true",
		help="List the packages that would be installed and exit.",
	)

	# Use parse_known_args to ensure extra or unexpected arguments don't crash argument parsing
	args, unknown = parser.parse_known_args()

	# Collect any leftover non-flag arguments as positional packages
	extra_packages = [u for u in unknown if not u.startswith("-")]
	if extra_packages:
		args.positional_packages.extend(extra_packages)

	return args


def main():
	# One capability record for the whole run.
	tui.init_ansi()
	cap = tui.detect()

	# The whole page is one panel: every line is a body row, nothing prints
	# outside the box until the run is over.
	rows = []

	def log(kind, text):
		rows.extend(_status_rows(kind, text, cap))

	def flush():
		print(tui.panel("DEPENDENCY INSTALLER", rows, cap=cap))

	args = parse_arguments()

	# Combine positional and flag-based explicitly requested packages
	explicit_packages = set()
	if args.positional_packages:
		explicit_packages.update(args.positional_packages)
	if args.flag_packages:
		explicit_packages.update(args.flag_packages)

	scanned_imports = {}

	# Determine scanning behavior
	should_scan = not (explicit_packages and args.skip_scan)

	if should_scan:
		scan_dirs = scan_paths(args)
		for target_dir in scan_dirs:
			if os.path.isdir(target_dir):
				log("info", f"Scanning directory: {target_dir}")
			else:
				log("warn", f"Directory '{target_dir}' does not exist.")
		scanned_imports = collect_imports(
			[path for path in scan_dirs if os.path.isdir(path)],
			exclude=__file__,
			log=log,
		)

	# Resolve scanned imports against the reviewed map. Local modules and
	# platform-gated stdlib drop out; unknown names are refused, never guessed.
	installs, unknown = classify_files(scanned_imports)
	for name in unknown:
		log("warn", f"Skipping unknown import '{name}' (no reviewed package).")

	# Explicitly requested packages are always processed directly.
	planned = []
	seen = set()
	for package in sorted(explicit_packages):
		resolved = PACKAGE_MAP.get(package, package)
		if resolved not in seen:
			seen.add(resolved)
			planned.append((package, resolved))
	for name, package in installs:
		if package not in seen:
			seen.add(package)
			planned.append((name, package))

	if not planned:
		rows.append("No packages specified and all scanned dependencies are satisfied.")
		flush()
		return

	if args.list_only or args.dry_run:
		for name, package in planned:
			label = package if name == package else f"{package} (for '{name}')"
			log("info", f"Would install {label}")
		flush()
		return

	if not ensure_pip(cap, log):
		flush()
		sys.exit(1)

	failed_packages = []
	successful_packages = []

	for name, package in planned:
		log("info", f"Installing '{package}'...")
		success, tail = install_package(package)
		if success:
			successful_packages.append(package)
		else:
			failed_packages.append(package)
			log("warn", f"Failed to install '{package}'.")
			for line in tail:
				rows.append("    " + line)

	rows.append("")
	rows.append(tui.section("INSTALLATION SUMMARY", cap=cap))
	summary = []
	if successful_packages:
		summary.append((f"Successfully processed ({len(successful_packages)})",
						", ".join(successful_packages)))
	if failed_packages:
		summary.append((f"Failed to install ({len(failed_packages)})",
						", ".join(failed_packages)))
	key_width = max((len(key) for key, _ in summary), default=1)
	rows.extend(tui.field(key, value, width=key_width, cap=cap)
				for key, value in summary)
	if failed_packages:
		rows.extend(_status_rows(
			"warn", "Continuing execution despite missing packages...", cap))
	else:
		rows.extend(_status_rows(
			"ok", "All dependencies were processed successfully.", cap))
	flush()


if __name__ == "__main__":
	main()
