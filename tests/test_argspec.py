# Runtime build_parser contract and AST fallback
"""The launcher reads a script's arguments from its `build_parser()` in an
isolated subprocess; a script that does not expose one still gets the AST
reader from #80, and a source with no literal `add_argument` gets nothing."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
for entry in (str(REPO), str(Path(__file__).resolve().parent)):
	if entry not in sys.path:
		sys.path.insert(0, entry)

import support  # noqa: E402
from utils import argspec
from utils.paths import REPO_ROOT

setUpModule, tearDownModule = support.module_isolation()


def script_path(name):
	return os.path.join(REPO_ROOT, "scripts", name, "__main__.py")


class SerializerTest(unittest.TestCase):
	"""The versioned JSON contract, independent of any script."""

	def parser(self):
		parser = argparse.ArgumentParser(prog="demo")
		parser.add_argument("--verbose", action="store_true")
		parser.add_argument("--out", metavar="PATH", default="dist")
		parser.add_argument("--tag", action="append")
		parser.add_argument("--secret", help=argparse.SUPPRESS)
		parser.add_argument("files", nargs="+")
		return parser

	def test_options_drop_help_and_suppressed_entries(self):
		spec = argspec.serialize(self.parser(), script="demo")
		flags = [option["flags"] for option in spec["options"]]
		self.assertEqual(spec["spec_version"], argspec.SPEC_VERSION)
		self.assertEqual(spec["script"], "demo")
		self.assertIn(["--verbose"], flags)
		self.assertNotIn(["--secret"], flags)
		self.assertNotIn(["-h", "--help"], flags)

	def test_flags_carry_value_and_multiplicity(self):
		spec = argspec.serialize(self.parser())
		options = {tuple(option["flags"]): option
				   for option in spec["options"]}
		self.assertFalse(options[("--verbose",)]["takes_value"])
		out = options[("--out",)]
		self.assertTrue(out["takes_value"])
		self.assertFalse(out["multiple"])
		self.assertEqual(out["hint"], "PATH")
		self.assertEqual(out["default"], "dist")
		self.assertTrue(options[("--tag",)]["multiple"])

	def test_positionals_and_subparsers_are_recursive(self):
		parser = argparse.ArgumentParser()
		parser.add_argument("target")
		commands = parser.add_subparsers(dest="command")
		run = commands.add_parser("run")
		run.add_argument("--fast", action="store_true")
		spec = argspec.serialize(parser)
		self.assertEqual(spec["positionals"][0]["dest"], "target")
		self.assertEqual(spec["subparsers"]["dest"], "command")
		self.assertEqual(
			spec["subparsers"]["commands"]["run"]["options"][0]["flags"],
			["--fast"])


class PilotRowsTest(unittest.TestCase):
	"""The three pilot scripts resolve through the runtime contract."""

	def rows(self, name):
		spec = argspec.runtime_spec(script_path(name))
		self.assertIsNotNone(spec, name)
		return argspec.rows_from_spec(spec)

	def test_count_keeps_boolean_and_valued_rows(self):
		rows = {row["dest"]: row for row in self.rows("count")}
		self.assertTrue(rows["raw"]["boolean"])
		self.assertFalse(rows["dirs"]["boolean"])
		self.assertEqual(rows["dirs"]["hint"], "dirs")
		self.assertEqual(rows["directory"]["default"], ".")

	def test_services_exposes_its_flags_without_an_absolute_default(self):
		"""#nit: the config hint is the dest, never the install path."""
		rows = {row["flag"]: row for row in self.rows("services")}
		self.assertTrue(rows["--print"]["boolean"])
		self.assertFalse(rows["--config"]["boolean"])
		self.assertIsNone(rows["--config"]["default"])
		self.assertEqual(rows["--config"]["hint"], "config")

	def test_webp_keeps_metavar_hints_and_its_default(self):
		rows = {row["flag"]: row for row in self.rows("webp")}
		self.assertEqual(rows["-q"]["hint"], "NN")
		self.assertIsNotNone(rows["-q"]["default"])
		self.assertEqual(rows["-v"]["hint"], "FILE")
		self.assertTrue(rows["--lossless"]["boolean"])


class FallbackTest(unittest.TestCase):
	"""Scripts outside the convention keep the AST reader or the manual box."""

	def test_timeout_is_a_failed_resolution(self):
		with mock.patch.object(argspec.subprocess, "run",
							   side_effect=subprocess.TimeoutExpired("x", 5)):
			self.assertIsNone(argspec._run(script_path("count")))

	def test_second_resolution_reuses_the_memory_cache(self):
		path = script_path("count")
		first = argspec.runtime_spec(path)
		self.assertIsNotNone(first)
		with mock.patch.object(argspec, "_run",
							   side_effect=AssertionError("spawned")):
			self.assertIs(argspec.runtime_spec(path), first)

	def test_script_without_build_parser_has_no_runtime_spec(self):
		path = script_path("alias")
		self.assertFalse(argspec.has_build_parser(path))
		self.assertIsNone(argspec.runtime_spec(path))

	def test_ast_reader_still_reads_a_hand_declared_parser(self):
		source = ("import argparse\n"
				  "parser = argparse.ArgumentParser()\n"
				  "parser.add_argument('--x', action='store_true')\n")
		specs = argspec.specs_from_source(source)
		self.assertEqual(specs[0]["name"], "--x")
		self.assertTrue(specs[0]["boolean"])

	def test_unresolvable_build_parser_falls_back_without_raising(self):
		# The probe must resolve as a module, or `_module_name` returns None
		# before the child ever imports it and the raise is never reached. It is
		# written outside the checkout (which the suite write-guards) and the
		# resolver's root is pointed at that temp dir; the real root stays on the
		# child's PYTHONPATH so `utils.argspec` still imports.
		folder = Path(tempfile.mkdtemp())
		path = folder / "unresolvable_probe.py"
		path.write_text(
			"def build_parser():\n\traise RuntimeError('boom')\n",
			encoding="utf-8")
		try:
			with mock.patch.object(argspec, "REPO_ROOT", str(folder)), \
					mock.patch.dict(os.environ,
									{"PYTHONPATH": str(REPO_ROOT)}):
				self.assertIsNotNone(argspec._module_name(str(path)))
				self.assertIsNone(argspec.runtime_spec(str(path)))
				self.assertEqual(argspec.describe(str(path)), [])
		finally:
			shutil.rmtree(folder, ignore_errors=True)

	def test_missing_script_describes_as_empty(self):
		self.assertEqual(argspec.describe(os.path.join(REPO_ROOT, "nope.py")),
						 [])


class DiskCacheTest(unittest.TestCase):
	"""The file cache round-trips and invalidates on stat/format drift."""

	def setUp(self):
		self.folder = tempfile.mkdtemp()
		self.path = Path(self.folder) / argspec.CACHE_FILE
		self.patch = mock.patch.object(argspec, "_cache_path",
									   return_value=self.path)
		self.patch.start()
		argspec._MEMORY.clear()
		argspec._DISK = None

	def tearDown(self):
		self.patch.stop()
		argspec._MEMORY.clear()
		argspec._DISK = None
		shutil.rmtree(self.folder, ignore_errors=True)

	def test_second_resolution_reads_the_disk_cache(self):
		path = script_path("count")
		first = argspec.runtime_spec(path)
		self.assertIsNotNone(first)
		self.assertTrue(self.path.exists())
		argspec._MEMORY.clear()
		argspec._DISK = None
		with mock.patch.object(argspec, "_run",
							   side_effect=AssertionError("spawned")):
			self.assertEqual(argspec.runtime_spec(path), first)

	def test_stale_stat_or_format_invalidates_the_entry(self):
		path = script_path("count")
		self.assertIsNotNone(argspec.runtime_spec(path))
		real = os.path.realpath(path)
		fresh = {"spec_version": argspec.SPEC_VERSION, "script": "fresh",
				 "options": [], "positionals": []}
		for drift in ({"mtime_ns": -1}, {"size": -1},
					  {"format": argspec.CACHE_VERSION + 1}):
			cached = dict(argspec._DISK[real])
			cached.update(drift)
			argspec._DISK[real] = cached
			argspec._MEMORY.clear()
			with mock.patch.object(argspec, "_run", return_value=fresh):
				self.assertIs(argspec.runtime_spec(path), fresh)
			saved = argspec._DISK[real]
			self.assertEqual(saved["format"], argspec.CACHE_VERSION)
			self.assertEqual(saved["spec"], fresh)
