# Cross-platform smoke tests for the catro-scripts wrapper collection
"""
		CROSS-PLATFORM SMOKE SUITE
		==========================
Stdlib-only regression net for the whole repository. Every test drives the real
scripts through `sys.executable` (never the ambient "python") so the suite is
portable and independent of whichever interpreter launched it.

Rules this suite keeps:
	- The repository root is derived from this file, so the suite runs from any
	  working directory.
	- Child processes get a bytecode cache outside the repository
	  (PYTHONPYCACHEPREFIX), so a run does not litter the tree it tests.
	- Child environments are built with `support.clean_env()`: colour, theme and
	  glyph switches never leak in from the developer's shell.
	- Every child process is bounded by a timeout and gets stdin=DEVNULL unless
	  the test is specifically about interactive behavior.
	- Missing platform tooling produces a skip with an explicit reason, never a
	  silent pass or a fake green.

Run from the repo root:
	python -m unittest discover -s tests -v
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# The suite lives in <repo>/tests/, so the repository root is the parent of the
# directory holding this file. Resolving it from __file__ keeps the suite
# cwd-independent (see the "run from a different cwd" check in the task spec).
REPO = Path(__file__).resolve().parents[1]
if str(Path(__file__).resolve().parent) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import clean_env  # noqa: E402  (test helper, not production)

# No single smoke run should ever take longer than this.
TIMEOUT = 60

# Every box-drawing glyph the table can emit; plain (piped) output must contain
# none of them.
BOX_GLYPHS = "\u2500\u2502\u250c\u2510\u2514\u2518\u251c\u2524\u252c\u2534\u253c"

# The header line of the plain-mode `list` table; `catro-scripts list | cut -f2`
# and friends depend on this exact shape.
LIST_HEADER = "ID\tScript Name\tSize\tDescription"

# Scripts that must refuse a non-interactive terminal with exit code 2.
TTY_SCRIPTS = (
	"keygen",
	"screensaver",
	"fakeserver",
	"mdreader",
	"jsonl_monitor",
	"image_generator",
	"image_resizer",
	"ts_setup",
)

# Matches either quoting style of the __main__ guard; a source-scan test that
# only knew double quotes would silently skip scripts.
MAIN_GUARD = re.compile(r"""if\s+__name__\s*==\s*['"]__main__['"]""")

# Bytecode cache shared by every child process, created once per run and
# removed afterwards. Keeping it outside the repo means `git status` stays
# clean and the tests never write into the tree under test.
_pycache_dir = None


def setUpModule():
	global _pycache_dir
	_pycache_dir = tempfile.TemporaryDirectory(prefix="cs-smoke-pycache-")


def tearDownModule():
	if _pycache_dir is not None:
		_pycache_dir.cleanup()


def child_env(**overrides):
	"""Environment for a child process, with the out-of-tree bytecode cache."""
	env = clean_env()
	if _pycache_dir is not None:
		env["PYTHONPYCACHEPREFIX"] = _pycache_dir.name
	# Scripts now live in packages under scripts/; make the checkout importable
	# for a `python scripts/<id>/__main__.py` run from any cwd.
	env["PYTHONPATH"] = str(REPO)
	env.update(overrides)
	return env


def run(args, cwd=None, env=None, stdin=subprocess.DEVNULL, timeout=TIMEOUT):
	"""Run a child process with bounded time and captured bytes.

	`args` is a list for normal invocations, or a full command-line string when
	a test needs to hand cmd.exe an exactly-quoted line.
	"""
	return subprocess.run(
		args,
		cwd=str(cwd if cwd is not None else REPO),
		env=env if env is not None else child_env(),
		stdin=stdin,
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		timeout=timeout,
	)


def text(raw):
	"""Decode captured output without ever raising on odd bytes."""
	return raw.decode("utf-8", "replace")


def scripts():
	"""Every script package's `__main__.py`, sorted for deterministic reporting."""
	return sorted((REPO / "scripts").glob("*/__main__.py"))


def source(path):
	return path.read_text(encoding="utf-8", errors="replace")


def failure_detail(proc):
	"""Compact one-line diagnosis for an assertion message."""
	detail = text(proc.stderr).strip() or text(proc.stdout).strip()
	return detail[-1200:]


def wrapper_command(argv):
	"""Build an invocation of the OS wrapper that keeps argv intact.

	POSIX: bash receives the argument vector directly, so metacharacters and
	argument counts are the shell's problem, not ours.

	Windows: cmd.exe is used, and its command line is passed as one string.
	cmd strips the single outermost pair of quotes after `/c`, so the whole
	line is shaped as `""<bat>" <quoted args>"`: the inner pair keeps the batch
	path quoted (it contains no spaces here, but the form stays correct for
	paths that do), and the outer pair stops the first token from losing its
	quotes. Every argument is quoted individually so `&`, `|`, `(` and `)`
	inside a token reach Python as one literal argument instead of splitting
	the command. This is exactly the `cmd /c ""prog" args"` convention.
	"""
	if os.name == "nt":
		quoted = " ".join('"{}"'.format(arg) for arg in argv)
		return 'cmd /d /c ""{}" {}"'.format(REPO / "catro-scripts.bat", quoted)
	return [shutil.which("bash"), str(REPO / "catro-scripts.sh")] + list(argv)


class SmokeTests(unittest.TestCase):
	"""One test per historical breakage; names are part of the contract."""

	def test_all_scripts_compile(self):
		"""Every file must at least parse under the baseline interpreter."""
		with tempfile.TemporaryDirectory() as td:
			proc = run([sys.executable, "-m", "compileall", "-q", str(REPO)], cwd=td)
		self.assertEqual(proc.returncode, 0,
						 "compileall failed:\n{}".format(failure_detail(proc)))

	def test_modules_import(self):
		"""Top-level modules must import cleanly (no side effects at import)."""
		failures = []
		for path in scripts():
			# mdreader may pip-install windows-curses on import; the suite
			# must never install packages, so it is covered by the --help and
			# tty tests instead.
			if path.parent.name == "mdreader":
				continue
			proc = run([sys.executable, "-c",
						"import scripts.%s.__main__" % path.parent.name], cwd=REPO)
			if proc.returncode != 0:
				failures.append("{} (rc={}): {}".format(
					path.parent.name, proc.returncode, text(proc.stderr).strip()[-800:]))
		self.assertEqual(failures, [], "modules failed to import:\n" +
						 "\n".join(failures))

	def test_argparse_help(self):
		"""`--help` must work for every argparse script, interactive or not."""
		candidates = [
			path for path in scripts()
			if "argparse.ArgumentParser" in source(path) and MAIN_GUARD.search(source(path))
		]
		names = {path.parent.name for path in candidates}
		# Guard against a vacuous pass if the source scan ever stops matching.
		self.assertIn("sanitize", names,
					  "sanitize has argparse but was not detected")
		self.assertGreaterEqual(len(names), 10,
								"argparse discovery collapsed: {}".format(sorted(names)))
		for path in candidates:
			with self.subTest(script=path.parent.name), tempfile.TemporaryDirectory() as td:
				# Run outside the repo: --help must not depend on the cwd.
				proc = run([sys.executable, str(path), "--help"], cwd=td)
				both = (text(proc.stdout) + text(proc.stderr)).lower()
				self.assertEqual(proc.returncode, 0,
								 "{} --help exited {}\n{}".format(
									 path.parent.name, proc.returncode, failure_detail(proc)))
				self.assertIn("usage:", both,
							  "{} --help printed no usage line:\n{}".format(
								  path.parent.name, failure_detail(proc)))

	def test_tty_preflight_exit_2(self):
		"""Interactive tools must refuse a piped stdin instead of crashing."""
		for name in TTY_SCRIPTS:
			with self.subTest(script=name):
				if name == "mdreader":
					# mdreader imports curses + rich and tries to pip-install a
					# missing one, which hangs in an offline container: only
					# exercise it where both are already importable.
					probe = run([sys.executable, "-c", "import curses, rich"])
					if probe.returncode != 0:
						self.skipTest("mdreader.py needs curses and rich: " +
									  failure_detail(probe))
				proc = run([sys.executable,
							str(REPO / "scripts" / name / "__main__.py")])
				stderr = text(proc.stderr)
				self.assertEqual(proc.stdout, b"",
								 "{} wrote to stdout before refusing: {!r}".format(
									 name, proc.stdout[:200]))
				self.assertEqual(proc.returncode, 2,
								 "{} exited {}, expected 2\n{}".format(
									 name, proc.returncode, stderr[-1200:]))
				self.assertIn("interactive terminal", stderr,
							  "{} gave no preflight message:\n{}".format(name, stderr[-1200:]))
				self.assertNotIn("Traceback", stderr,
								 "{} crashed instead of refusing:\n{}".format(name, stderr[-1200:]))

	def test_list_encode_failure_is_not_silent(self):
		"""A non-ASCII cell must still fail loudly on an ASCII stdout.

		The contract narrowed this: a console that cannot encode box glyphs
		degrades to ASCII boxes, but text that even ASCII cannot encode is still
		a hard failure, never a silent exit 0.
		"""
		code = (
			"import importlib.util, sys\n"
			"spec = importlib.util.spec_from_file_location('listmod', sys.argv[1])\n"
			"mod = importlib.util.module_from_spec(spec)\n"
			"spec.loader.exec_module(mod)\n"
			"mod.scan.get_description = lambda _path: 'caf\\u00e9 unencodable'\n"
			"sys.exit(mod.main([]))\n"
		)
		env = child_env(PYTHONIOENCODING="ascii", PYTHONUTF8="0")
		proc = run([sys.executable, "-c", code,
					str(REPO / "program" / "views_list.py")], env=env)
		self.assertNotEqual(proc.returncode, 0,
							"list.py exited 0 after failing to encode a cell:\n{}".format(
								failure_detail(proc)))
		self.assertIn("UnicodeEncodeError", text(proc.stderr),
					  "list.py did not report the encoding failure:\n{}".format(
						  failure_detail(proc)))

	def test_legacy_console_pipe_still_gets_plain_records(self):
		"""A cp1252 *pipe* must keep the TAB layout and exit 0, not a traceback.

		This used to assert "ASCII boxes", which passed for the wrong reason:
		off a tty `list.py` is plain whatever `caps.unicode` says, so no glyph
		fallback was ever exercised. The structure is what matters at a pipe:
		the header is one TAB record, every record has four fields, and there
		are no box glyphs and no escapes. The glyph decision is pinned where
		unicode is the deciding factor (a tty, in ListNoColorTest).
		"""
		env = child_env(PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
		proc = run([sys.executable, str(REPO / "list.py")], env=env)
		self.assertEqual(proc.returncode, 0,
						 "list.py failed on a cp1252 pipe:\n{}".format(
							 failure_detail(proc)))
		try:
			out = proc.stdout.decode("ascii")
		except UnicodeDecodeError as error:
			self.fail("cp1252 pipe output was not pure ASCII: {}".format(error))
		lines = out.splitlines()
		self.assertIn(LIST_HEADER, lines,
					  "cp1252 pipe lost the TAB header:\n" + out[:400])
		records = lines[lines.index(LIST_HEADER) + 1:]
		records = [line for line in records if line.strip()]
		footer = next(index for index, line in enumerate(records)
					  if line.startswith("Total scripts found:"))
		records = records[:footer]
		self.assertTrue(records, "cp1252 pipe listed no scripts")
		for line in records:
			self.assertEqual(len(line.split("\t")), 4,
							 "not a four-field TAB record: {!r}".format(line))
		for glyph in BOX_GLYPHS:
			self.assertNotIn(glyph, out, "pipe output carried a box glyph")
		self.assertNotIn("\x1b", out, "cp1252 output carried ANSI escapes")

	def test_wrapper_list_is_utf8(self):
		"""The wrapper must force UTF-8 so the plain table survives a pipe."""
		if os.name != "nt" and shutil.which("bash") is None:
			self.skipTest("bash is not on PATH")
		with tempfile.TemporaryDirectory() as td:
			# cwd stays a temp dir: list.py scans the script directory anyway,
			# and this guarantees the test cannot touch the repository.
			proc = run(wrapper_command(["list"]), cwd=td)
			self.assertEqual(proc.returncode, 0,
							 "wrapper list exited {}\n{}".format(
								 proc.returncode, failure_detail(proc)))
			# decode() raises if the wrapper emitted anything but valid UTF-8.
			out = proc.stdout.decode("utf-8")
			lines = out.splitlines()
			self.assertIn(LIST_HEADER, lines,
						  "piped list output lost its header line:\n" + out[:400])
			records = lines[lines.index(LIST_HEADER) + 1:]
			records = [line for line in records if line.strip()]
			# The footer follows the last record and ends the table.
			footer = next(index for index, line in enumerate(records)
						  if line.startswith("Total scripts found:"))
			records = records[:footer]
			expected = len([path for path in (REPO / "scripts").glob("*/__main__.py")
							if path.parent.name != "list"])
			self.assertEqual(len(records), expected,
							 "piped list emitted {} records, expected {}\n{}".format(
								 len(records), expected, out[:400]))
			for line in records:
				self.assertEqual(line.count("\t"), 3,
								 "record is not 4 TAB-separated fields: {!r}".format(line))
			self.assertNotIn("\x1b", out, "piped list output carried ANSI escapes")
			for glyph in BOX_GLYPHS:
				self.assertNotIn(glyph, out,
								 "piped list output kept the box glyph {!r}".format(glyph))

	@unittest.skipUnless(os.name == "nt", "the where.exe probe is Windows-only")
	def test_wrapper_finds_python_without_system32_on_path(self):
		"""Interpreter detection must not need where.exe to be reachable.

		where.exe lives in C:\\Windows\\System32, so a host whose PATH omits
		System32 makes the lookup fail with "not recognized" - which looks
		exactly like "no Python" when stderr is discarded. The wrapper used to
		probe through `where` and reported "no Python interpreter found" on a
		machine where `python --version` ran fine. Detection now runs the
		candidate, so a PATH holding only the interpreter must still work.
		"""
		interpreter = shutil.which("python")
		if interpreter is None:
			self.skipTest("no python on PATH to point the wrapper at")
		system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
		cmd = str(system_root / "System32" / "cmd.exe")
		# cmd.exe is invoked by absolute path on purpose: the whole point is a
		# PATH that cannot resolve System32 tools. Only the interpreter's own
		# directory remains, so `where` is unknown but `python` is not.
		env = child_env(PATH=str(Path(interpreter).parent))
		line = '{} /d /c ""{}" list"'.format(cmd, REPO / "catro-scripts.bat")
		with tempfile.TemporaryDirectory() as td:
			proc = run(line, cwd=td, env=env)
		self.assertEqual(proc.returncode, 0,
						 "wrapper lost the interpreter on a PATH without "
						 "System32\n{}".format(failure_detail(proc)))
		self.assertIn(LIST_HEADER, text(proc.stdout),
					  "wrapper never reached list.py:\n{}".format(
						  failure_detail(proc)))

	def test_wrapper_keeps_many_and_metachar_args(self):
		"""More than nine arguments and shell metacharacters must pass through."""
		if os.name != "nt" and shutil.which("bash") is None:
			self.skipTest("bash is not on PATH")
		names = ["d{}".format(i) for i in range(1, 12)]
		with tempfile.TemporaryDirectory() as td:
			argv = ["newfile"]
			for name in names:
				argv += ["-d", name]
			proc = run(wrapper_command(argv), cwd=td)
			self.assertEqual(proc.returncode, 0,
							 "wrapper newfile exited {}\n{}".format(
								 proc.returncode, failure_detail(proc)))
			# newfile treats each -d as "create this directory and descend", so
			# the eleven names must exist as a nested chain.
			current = Path(td)
			for name in names:
				current = current / name
				self.assertTrue(current.is_dir(),
								"missing directory {} (wrapper dropped arguments)".format(name))
		with tempfile.TemporaryDirectory() as td:
			# One token containing cmd's command separator: if the wrapper lets
			# cmd re-parse it, the directory is never created.
			proc = run(wrapper_command(["newfile", "-d", "a&b"]), cwd=td)
			self.assertEqual(proc.returncode, 0,
							 "wrapper newfile -d a&b exited {}\n{}".format(
								 proc.returncode, failure_detail(proc)))
			self.assertTrue((Path(td) / "a&b").is_dir(),
							"the single token 'a&b' was split or dropped")

	@unittest.skipUnless(shutil.which("git"), "git is not on PATH")
	def test_cs_index_is_lf(self):
		"""The extension-less dispatcher must stay LF in the index."""
		proc = run(["git", "show", ":cs"], cwd=REPO)
		self.assertEqual(proc.returncode, 0,
						 "git show :cs failed\n{}".format(failure_detail(proc)))
		self.assertNotIn(b"\r\n", proc.stdout,
						 "cs is stored with CRLF; bash will choke on the shebang")
		self.assertTrue(proc.stdout.startswith(b"#!"),
						"cs does not start with a shebang: {!r}".format(proc.stdout[:60]))
		eol = run(["git", "ls-files", "--eol", "cs"], cwd=REPO)
		self.assertEqual(eol.returncode, 0,
						 "git ls-files --eol cs failed\n{}".format(failure_detail(eol)))
		self.assertIn("i/lf", text(eol.stdout),
					  "git does not track cs as LF: {}".format(text(eol.stdout).strip()))

	def test_alias_writes_native_eols(self):
		"""alias.py must emit CRLF for .bat and LF for .sh."""
		with tempfile.TemporaryDirectory() as td:
			target = Path(td)
			# alias.py writes next to itself, so run a copy from a temp dir to
			# keep the repository untouched.
			shutil.copy2(str(REPO / "scripts" / "alias" / "__main__.py"),
						 str(target / "alias.py"))
			# alias.py renders through the sibling `tui` package and imports
			# the shared `utils` helpers, so a copy taken out of the checkout
			# has to carry both libraries with it.
			shutil.copytree(REPO / "tui", target / "tui",
							ignore=shutil.ignore_patterns("__pycache__"))
			shutil.copytree(REPO / "utils", target / "utils",
							ignore=shutil.ignore_patterns("__pycache__"))
			# The shipped theme document is part of that library.
			shutil.copytree(REPO / "themes", target / "themes")

			proc = run([sys.executable, "alias.py", "smokealias"], cwd=td)
			self.assertEqual(proc.returncode, 0,
							 "alias.py exited {}\n{}".format(
								 proc.returncode, failure_detail(proc)))
			# The alias name lives in the file name: both wrappers are generic
			# dispatchers whose body only points at catro-scripts, so asserting
			# the name inside the body would test a behavior the script never
			# had. Name-in-path plus dispatcher target is what actually breaks.
			bat_path = target / "smokealias.bat"
			sh_path = target / "smokealias.sh"
			self.assertTrue(bat_path.is_file(), "alias.py created no smokealias.bat")
			self.assertTrue(sh_path.is_file(), "alias.py created no smokealias.sh")
			bat = bat_path.read_bytes()
			sh = sh_path.read_bytes()
			self.assertIn(b"\r\n", bat, "the .bat alias has no CRLF line endings")
			self.assertNotIn(b"\n", bat.replace(b"\r\n", b""),
							 "the .bat alias has a bare LF line ending")
			self.assertNotIn(b"\r", sh, "the .sh alias has CR line endings")
			self.assertIn(b"catro-scripts", bat, "the .bat alias does not call the dispatcher")
			self.assertIn(b"catro-scripts", sh, "the .sh alias does not call the dispatcher")

	def test_docs_match_repo(self):
		"""README must describe the repo as it is, not as it used to be."""
		readme = text((REPO / "README.md").read_bytes())
		lowered = readme.lower()
		self.assertNotIn("extractframe", lowered,
						 "README still documents the removed extractframe script")
		self.assertIn("3.11", readme, "README no longer states the 3.11+ baseline")
		self.assertIn("`action`", readme, "README does not document the action macro runner")
		self.assertTrue((REPO / "scripts" / "keygen" / "__main__.py").is_file(),
						"keygen script is missing")
		self.assertIn("`keygen`", readme, "README has no keygen bullet")

	def test_exifcopy_missing_dependency_is_friendly(self):
		"""exifcopy must name the missing piexif and still show its usage text."""
		with tempfile.TemporaryDirectory() as td:
			# Simulate a machine without a working piexif: a module on PYTHONPATH
			# that raises on import, which shadows any real installation.
			(Path(td) / "piexif.py").write_text('raise ImportError("simulated")\n',
												encoding="utf-8")
			env = child_env(PYTHONPATH=os.pathsep.join([str(Path(td)), str(REPO)]))

			# A real run: two arguments so the usage guard passes and the copy
			# path is the one that discovers the missing dependency.
			proc = run([sys.executable,
						str(REPO / "scripts" / "exifcopy" / "__main__.py"),
						"missing_src.jpg", "missing_dst.jpg"], env=env)
			both = text(proc.stdout) + text(proc.stderr)
			self.assertEqual(proc.returncode, 1,
							 "exifcopy exited {} without piexif\n{}".format(
								 proc.returncode, both[-1200:]))
			self.assertIn("'piexif' library is not installed", both,
						  "exifcopy gave no friendly message:\n{}".format(both[-1200:]))
			self.assertIn("-m pip install piexif", both,
						  "exifcopy printed no install hint:\n{}".format(both[-1200:]))
			self.assertNotIn("Traceback", both,
							 "exifcopy crashed instead of reporting:\n{}".format(both[-1200:]))

			# The usage path must never require the dependency.
			proc = run([sys.executable,
						str(REPO / "scripts" / "exifcopy" / "__main__.py")], env=env)
			both = text(proc.stdout) + text(proc.stderr)
			self.assertIn("Usage:", both,
						  "exifcopy lost its usage text without piexif:\n{}".format(both[-1200:]))
			self.assertNotIn("Traceback", both,
							 "exifcopy crashed on the usage path:\n{}".format(both[-1200:]))


if __name__ == "__main__":
	unittest.main()
