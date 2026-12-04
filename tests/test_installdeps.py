# Focused tests for the dependency installer
"""
			INSTALLDEPENDENCIES TESTS
			========================
The scanner must never turn a relative import, a repo-local module, a
platform-only stdlib name or an unreviewed import into a pip target, and it
must capture pip output rather than leaking it into the panel.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

from scripts.installdeps import __main__ as installdeps  # noqa: E402


def _args(**overrides):
	base = dict(
		positional_packages=[], flag_packages=None, workdir=None,
		skip_scan=False, include_dev=False, dry_run=False, list_only=False,
	)
	base.update(overrides)
	return Namespace(**base)


class ImportParsingTests(unittest.TestCase):
	"""get_imports_from_file drops non-runtime imports."""

	def _write(self, text, encoding="utf-8"):
		handle = tempfile.NamedTemporaryFile(
			"w", suffix=".py", delete=False, encoding=encoding)
		self.addCleanup(os.unlink, handle.name)
		handle.write(text)
		handle.close()
		return handle.name

	def test_relative_and_type_checking_are_skipped(self):
		path = self._write(
			"import os\n"
			"from .canvas import Canvas\n"
			"from ..widgets import X\n"
			"from . import sibling\n"
			"from typing import TYPE_CHECKING\n"
			"if TYPE_CHECKING:\n"
			"    import heavy_optional\n"
			"else:\n"
			"    import fallback\n"
			"from .runtime import thing\n"
		)
		self.assertEqual(
			installdeps.get_imports_from_file(path),
			{"os", "typing", "fallback"},
		)

	def test_bom_file_parses(self):
		path = self._write("import requests\n", encoding="utf-8-sig")
		self.assertIn("requests", installdeps.get_imports_from_file(path))


class ClassificationTests(unittest.TestCase):
	"""classify_imports refuses local, off-platform and unknown names."""

	def test_local_and_platform_are_skipped_unknown_is_refused(self):
		other_platform = (
			"msvcrt" if installdeps._platform() == "posix" else "fcntl")
		names = {"tui", other_platform, "PIL", "totally_unreviewed"}
		filepath = os.path.join(str(REPO), "scripts", "installdeps", "__main__.py")
		with patch.object(installdeps, "is_module_available", return_value=False):
			installs, unknown = installdeps.classify_imports(names, filepath)
		self.assertEqual(installs, [("PIL", "Pillow")])
		self.assertEqual(unknown, ["totally_unreviewed"])

	def test_sibling_module_is_local(self):
		filepath = os.path.join(str(REPO), "tests", "test_installdeps.py")
		self.assertTrue(installdeps.is_local_import("support", filepath))
		self.assertFalse(installdeps.is_local_import("requests", filepath))

	def test_platform_only_is_one_sided(self):
		import os as _os
		if _os.name == "nt":
			self.assertTrue(installdeps.is_platform_only("fcntl"))
			self.assertFalse(installdeps.is_platform_only("msvcrt"))
		else:
			self.assertTrue(installdeps.is_platform_only("msvcrt"))
			self.assertFalse(installdeps.is_platform_only("fcntl"))

	def test_classify_files_uses_each_importing_file(self):
		root = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, root, True)
		pkg = os.path.join(root, "probe")
		os.makedirs(pkg)
		entry = os.path.join(pkg, "__main__.py")
		with open(os.path.join(pkg, "helper.py"), "w", encoding="utf-8") as f:
			f.write("VALUE = 1\n")
		installs, unknown = installdeps.classify_files(
			{entry: {"helper", "totally_unreviewed"}})
		self.assertEqual(installs, [])
		self.assertEqual(unknown, ["totally_unreviewed"])


class ScanScopeTests(unittest.TestCase):
	"""Default scan is scripts/ only; tests require --include-dev."""

	def test_default_scan_is_scripts_only(self):
		paths = installdeps.scan_paths(_args())
		self.assertEqual(paths, [os.path.join(installdeps.REPO_ROOT, "scripts")])

	def test_include_dev_adds_tests(self):
		paths = installdeps.scan_paths(_args(include_dev=True))
		self.assertEqual(
			paths,
			[os.path.join(installdeps.REPO_ROOT, "scripts"),
			 os.path.join(installdeps.REPO_ROOT, "tests")],
		)

	def test_workdir_is_exact(self):
		self.assertEqual(
			installdeps.scan_paths(_args(workdir=".")), [os.getcwd()])

	def test_iter_files_never_descends_excluded(self):
		files = list(installdeps._iter_files(
			os.path.join(installdeps.REPO_ROOT, "scripts")))
		self.assertTrue(files)
		for path in files:
			parts = Path(path).parts
			self.assertNotIn("__pycache__", parts)
			self.assertNotIn(".devteam", parts)

	def test_scan_collects_probe_main_and_excludes_only_installer(self):
		root = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, root, True)
		pkg = os.path.join(root, "probe")
		os.makedirs(pkg)
		entry = os.path.join(pkg, "__main__.py")
		with open(entry, "w", encoding="utf-8") as handle:
			handle.write("import requests\n")

		found = installdeps.collect_imports(
			[root], exclude=installdeps.__file__)
		self.assertIn(entry, found)
		self.assertIn("requests", found[entry])

		# The installer's own file is skipped, but every other __main__.py is
		# a package entrypoint and must be scanned.
		repo_scan = installdeps.collect_imports(
			[os.path.join(installdeps.REPO_ROOT, "scripts")],
			exclude=installdeps.__file__)
		self.assertNotIn(os.path.abspath(installdeps.__file__),
						 {os.path.abspath(path) for path in repo_scan})
		self.assertGreater(len(repo_scan), 1)
		self.assertTrue(any(os.path.basename(path) == "__main__.py"
							for path in repo_scan))


class InstallCaptureTests(unittest.TestCase):
	"""install_package captures pip output and returns only the failure tail."""

	def test_success_returns_no_tail(self):
		with patch.object(installdeps.subprocess, "run") as run:
			success, tail = installdeps.install_package("Pillow")
		self.assertTrue(success)
		self.assertEqual(tail, [])
		kwargs = run.call_args.kwargs
		self.assertTrue(kwargs["check"])
		self.assertTrue(kwargs["capture_output"])
		self.assertEqual(
			run.call_args.args[0],
			[installdeps.sys.executable, "-m", "pip", "install", "Pillow"],
		)

	def test_failure_returns_last_lines(self):
		error = subprocess.CalledProcessError(
			1, ["pip"], output="Collecting\nERROR: one\nERROR: two",
			stderr="junk")
		with patch.object(installdeps.subprocess, "run", side_effect=error):
			success, tail = installdeps.install_package("bogus")
		self.assertFalse(success)
		self.assertEqual(tail, ["Collecting", "ERROR: one", "ERROR: two", "junk"])


if __name__ == "__main__":
	unittest.main()
