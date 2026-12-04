# Tests for the host service dashboard
"""
			SERVICE DASHBOARD TESTS
			========================
Behaviour of services.py: config validation, check mapping, Docker discovery,
the starred shortlist records, the rainbow-on-black pretty rows and the
start/stop command resolution. Checks are driven through fake runners so the
suite never touches Docker, the network or a real port.

Run with:
	python -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))
if str(Path(__file__).resolve().parent) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parent))

import tui  # noqa: E402
from scripts.services import __main__ as services  # noqa: E402
from support import clean_env, module_isolation  # noqa: E402

setUpModule, tearDownModule = module_isolation()


def cap(level="none", plain=True, width=100, unicode=False, isatty=False):
	return tui.Capabilities(level=level, unicode=unicode, width=width,
							isatty=isatty, plain=plain, reason="test")


def service(name="Alpha", starred=False, checks=None, group="apps", **extra):
	entry = {
		"name": name,
		"group": group,
		"starred": starred,
		"url": extra.pop("url", ""),
		"start": extra.pop("start", ""),
		"stop": extra.pop("stop", ""),
		"checks": checks if checks is not None else [{"type": "port", "port": 1}],
	}
	entry.update(extra)
	return entry


def entry(name="Alpha", starred=False, state="up", detail="ok", checks=None, **extra):
	return services.Entry(service(name, starred, checks, **extra),
						  services.ServiceResult(state, detail, ()))


def result(code=0, stdout="", stderr=""):
	return services.CommandResult(code, stdout, stderr)


class ConfigTest(unittest.TestCase):
	"""Config errors are one clear message; bad entries only warn."""

	def write(self, document):
		handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
											encoding="utf-8")
		with handle:
			json.dump(document, handle)
		self.addCleanup(os.unlink, handle.name)
		return handle.name

	def test_missing_file_names_the_example(self):
		with self.assertRaises(services.ConfigError) as caught:
			services.load_config("no-such-services-config.json", cap())
		self.assertIn("services.example.json", str(caught.exception))

	def test_invalid_json_is_a_config_error(self):
		path = self.write({"services": []})
		Path(path).write_text("{not json", encoding="utf-8")
		with self.assertRaises(services.ConfigError):
			services.load_config(path, cap())

	def test_services_must_be_a_list(self):
		with self.assertRaises(services.ConfigError):
			services.load_config(self.write({"services": {}}), cap())

	def test_valid_service_is_normalised(self):
		path = self.write({"services": [{
			"name": "Alpha", "starred": True,
			"checks": [{"type": "port", "port": "8080"}]}]})
		config = services.load_config(path, cap())
		self.assertEqual(len(config.services), 1)
		self.assertTrue(config.services[0]["starred"])
		self.assertEqual(config.services[0]["checks"][0]["port"], 8080)

	def test_bad_entry_warns_and_is_skipped(self):
		path = self.write({"services": [
			{"name": "", "checks": [{"type": "port", "port": 1}]},
			{"name": "Good", "checks": [{"type": "port", "port": 1}]},
		]})
		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			config = services.load_config(path, cap())
		self.assertEqual([item["name"] for item in config.services], ["Good"])
		self.assertIn("skipped", stderr.getvalue())

	def test_unknown_check_type_skips_the_service(self):
		path = self.write({"services": [{
			"name": "Alpha", "checks": [{"type": "carrier-pigeon"}]}]})
		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			config = services.load_config(path, cap())
		self.assertEqual(config.services, [])
		self.assertIn("unknown type", stderr.getvalue())

	def test_duplicate_names_are_reported_once(self):
		path = self.write({"services": [
			{"name": "Alpha", "checks": [{"type": "port", "port": 1}]},
			{"name": "alpha", "checks": [{"type": "port", "port": 2}]},
		]})
		stderr = io.StringIO()
		with contextlib.redirect_stderr(stderr):
			config = services.load_config(path, cap())
		self.assertEqual(len(config.services), 1)
		self.assertIn("duplicate", stderr.getvalue())

	def test_docker_defaults_and_excludes(self):
		path = self.write({"services": [], "docker": {"exclude": ["SkipMe"]}})
		config = services.load_config(path, cap())
		self.assertTrue(config.discover)
		self.assertEqual(config.exclude, ("skipme",))

	def test_refresh_seconds_is_not_a_setting_any_more(self):
		# The dashboard never re-probes on a timer, so an old config key must
		# not resurrect one: it is simply ignored by the loader.
		path = self.write({"services": [], "refresh_seconds": 0})
		config = services.load_config(path, cap())
		self.assertFalse(hasattr(config, "refresh"))


class HttpCheckTest(unittest.TestCase):
	"""http maps status, expected list and an optional body substring."""

	class Response:
		def __init__(self, code, body=""):
			self.code = code
			self.body = body

		def getcode(self):
			return self.code

		def read(self, size=-1):
			return self.body.encode("utf-8")

		def close(self):
			pass

	def check(self, **extra):
		check = {"type": "http", "url": "http://x/health", "expect": 200,
				 "contains": "", "verify": True, "timeout": 1}
		check.update(extra)
		return check

	def test_ok_status_is_up(self):
		with mock.patch.object(services.urllib.request, "urlopen",
							   return_value=self.Response(200)):
			self.assertEqual(services.check_http(self.check()).state, "up")

	def test_status_list_accepts_any_member(self):
		with mock.patch.object(services.urllib.request, "urlopen",
							   return_value=self.Response(401)):
			check = self.check(expect=[200, 401])
			self.assertEqual(services.check_http(check).state, "up")

	def test_wrong_status_is_down_and_names_it(self):
		with mock.patch.object(services.urllib.request, "urlopen",
							   return_value=self.Response(500)):
			outcome = services.check_http(self.check())
		self.assertEqual(outcome.state, "down")
		self.assertIn("500", outcome.detail)

	def test_missing_body_text_is_down(self):
		with mock.patch.object(services.urllib.request, "urlopen",
							   return_value=self.Response(200, "healthy")):
			outcome = services.check_http(self.check(contains="ready"))
		self.assertEqual(outcome.state, "down")
		self.assertIn("ready", outcome.detail)

	def test_unreachable_is_down_not_an_exception(self):
		error = urllib.error.URLError("refused")
		with mock.patch.object(services.urllib.request, "urlopen", side_effect=error):
			outcome = services.check_http(self.check())
		self.assertEqual(outcome.state, "down")
		self.assertIn("unreachable", outcome.detail)


class PortCheckTest(unittest.TestCase):
	"""port opens a connection; refusal is a state, not a crash."""

	def test_open_port_is_up(self):
		with mock.patch.object(socket, "create_connection",
							   return_value=mock.Mock(close=mock.Mock())):
			outcome = services.check_port(
				{"type": "port", "host": "127.0.0.1", "port": 1, "timeout": 1})
		self.assertEqual(outcome.state, "up")
		self.assertIn("open", outcome.detail)

	def test_closed_port_is_down(self):
		with mock.patch.object(socket, "create_connection",
							   side_effect=ConnectionRefusedError("refused")):
			outcome = services.check_port(
				{"type": "port", "host": "127.0.0.1", "port": 1, "timeout": 1})
		self.assertEqual(outcome.state, "down")
		self.assertIn("closed", outcome.detail)


class DockerCheckTest(unittest.TestCase):
	"""docker inspect output drives the container state."""

	def check(self, **extra):
		return {"type": "docker", "container": "kokoro", "timeout": 1}

	def test_running_healthy_is_up(self):
		runner = mock.Mock(return_value=result(stdout="running|healthy\n"))
		outcome = services.check_docker(self.check(), runner=runner)
		self.assertEqual(outcome.state, "up")
		self.assertIn("healthy", outcome.detail)

	def test_running_without_health_is_up(self):
		runner = mock.Mock(return_value=result(stdout="running|\n"))
		self.assertEqual(services.check_docker(self.check(), runner=runner).state, "up")

	def test_unhealthy_is_warn(self):
		runner = mock.Mock(return_value=result(stdout="running|unhealthy\n"))
		self.assertEqual(services.check_docker(self.check(), runner=runner).state, "warn")

	def test_exited_is_down(self):
		runner = mock.Mock(return_value=result(stdout="exited|\n"))
		outcome = services.check_docker(self.check(), runner=runner)
		self.assertEqual(outcome.state, "down")
		self.assertIn("exited", outcome.detail)

	def test_missing_container_is_down(self):
		runner = mock.Mock(return_value=result(1, stderr="Error: No such object: x"))
		outcome = services.check_docker(self.check(), runner=runner)
		self.assertIn("not found", outcome.detail)

	def test_docker_unavailable_is_down(self):
		runner = mock.Mock(return_value=result(None, stderr="docker: not found"))
		outcome = services.check_docker(self.check(), runner=runner)
		self.assertEqual(outcome.state, "down")
		self.assertIn("docker", outcome.detail)


class EvaluateTest(unittest.TestCase):
	"""Checks fold into up / warn / down without ever raising."""

	def test_all_up_is_up(self):
		calls = iter(["up", "up"])
		with mock.patch.dict(services.CHECKERS,
							 {"port": lambda check: services.CheckResult(
								 "up", next(calls))}):
			outcome = services.evaluate_service(service(checks=[
				{"type": "port", "port": 1}, {"type": "port", "port": 2}]))
		self.assertEqual(outcome.state, "up")
		self.assertEqual(len(outcome.checks), 2)

	def test_any_down_is_down(self):
		states = iter(["up", "down"])
		with mock.patch.dict(services.CHECKERS,
							 {"port": lambda check: services.CheckResult(
								 next(states), "x")}):
			outcome = services.evaluate_service(service(checks=[
				{"type": "port", "port": 1}, {"type": "port", "port": 2}]))
		self.assertEqual(outcome.state, "down")

	def test_warn_without_down_is_warn(self):
		states = iter(["up", "warn"])
		with mock.patch.dict(services.CHECKERS,
							 {"port": lambda check: services.CheckResult(
								 next(states), "x")}):
			outcome = services.evaluate_service(service(checks=[
				{"type": "port", "port": 1}, {"type": "port", "port": 2}]))
		self.assertEqual(outcome.state, "warn")

	def test_raising_checker_becomes_down(self):
		with mock.patch.dict(services.CHECKERS,
							 {"port": mock.Mock(side_effect=RuntimeError("boom"))}):
			outcome = services.evaluate_service(service())
		self.assertEqual(outcome.state, "down")
		self.assertIn("check error", outcome.detail)


class DiscoveryTest(unittest.TestCase):
	"""Running containers not named in the config become dynamic services."""

	def config(self, services_list, exclude=()):
		return services.Config(services_list, True, tuple(exclude))

	def test_unknown_containers_are_added(self):
		output = "kokoro\tkokoro:local\nstray\timage:latest\n"
		runner = mock.Mock(return_value=result(stdout=output))
		with mock.patch.object(services, "run_command", runner):
			found = services.discover_docker(
				self.config([service(name="kokoro")]), [service(name="kokoro")])
		self.assertEqual([item["name"] for item in found], ["stray"])
		self.assertTrue(found[0]["dynamic"])
		self.assertEqual(found[0]["checks"][0]["container"], "stray")

	def test_configured_containers_and_excludes_are_skipped(self):
		output = "api\timage\nnoisy\timage\n"
		runner = mock.Mock(return_value=result(stdout=output))
		configured = service(name="My API", checks=[
			{"type": "docker", "container": "api"}])
		with mock.patch.object(services, "run_command", runner):
			found = services.discover_docker(
				self.config([configured], exclude=("noisy",)), [configured])
		self.assertEqual(found, [])

	def test_docker_failure_returns_nothing(self):
		runner = mock.Mock(return_value=result(1, stderr="daemon down"))
		with mock.patch.object(services, "run_command", runner):
			self.assertEqual(services.discover_docker(self.config([]), []), [])

	def test_discovery_off_skips_docker(self):
		runner = mock.Mock()
		config = services.Config([], False, ())
		with mock.patch.object(services, "run_command", runner):
			self.assertEqual(services.discover_docker(config, []), [])
		runner.assert_not_called()

	def test_gather_keeps_config_order(self):
		config = self.config([service(name="One"), service(name="Two")])
		with mock.patch.object(services, "discover_docker", return_value=[]), \
				mock.patch.object(services, "evaluate_service",
								  return_value=services.ServiceResult("up", "ok", ())):
			entries = services.gather(config)
		self.assertEqual([item.service["name"] for item in entries], ["One", "Two"])


class ShortlistTest(unittest.TestCase):
	"""--print is a TSV record per starred service, in config order."""

	def test_only_starred_services_are_printed(self):
		stream = io.StringIO()
		services.render_shortlist([
			entry("Ollama", True, "up", "200"),
			entry("Hidden", False, "down", "closed"),
			entry("Kokoro", True, "warn", "starting"),
		], stream)
		self.assertEqual(stream.getvalue(),
						 "Ollama\tup\t200\nKokoro\twarn\tstarting\n")

	def test_service_markers(self):
		docker = [{"type": "docker", "container": "box"}]
		self.assertEqual(services.service_marker(service(starred=True)), " * ")
		self.assertEqual(services.service_marker(service(starred=False)), "   ")
		self.assertEqual(services.service_marker(service(starred=True, checks=docker)), "[*]")
		self.assertEqual(services.service_marker(service(starred=False, checks=docker)), "[ ]")


class PrettyTest(unittest.TestCase):
	"""--pretty is a rainbow ribbon on black, and plain text when colour is off."""

	def test_rainbow_paints_foreground_on_black(self):
		text = services.rainbow_text("abc", cap=cap(level="true", plain=False))
		self.assertIn("\x1b", text)
		self.assertIn("48;", text)  # a background SGR is what makes it black
		self.assertEqual(tui.strip_ansi(text), "abc")

	def test_rainbow_is_inert_without_colour(self):
		self.assertEqual(services.rainbow_text("abc", cap=cap()), "abc")
		self.assertEqual(services.rainbow_text("abc", cap=cap(level="none", plain=False)),
						 "abc")

	def test_pretty_rows_keep_alignment_and_fill_the_cell(self):
		entries = [entry("Ollama", True, "up", "200")]
		lines = services.pretty_lines(entries, 60, cap=cap())
		self.assertTrue(lines[0].startswith("Ollama"))
		self.assertEqual(len(lines[0]), 56)

	def test_pretty_shows_the_frontend_url(self):
		# The third column is what `enter` opens, not the probe detail.
		entries = [entry("Ollama", True, "up", "http://127.0.0.1:11434/api/tags 200",
						 url="http://127.0.0.1:11434")]
		line = services.pretty_lines(entries, 60, cap=cap())[0]
		self.assertIn("http://127.0.0.1:11434", line)
		self.assertNotIn("/api/tags", line)

	def test_pretty_uses_the_first_http_check_when_no_url(self):
		checks = [{"type": "http", "url": "http://127.0.0.1:8880/health",
				   "expect": 200, "contains": "", "verify": True, "timeout": 1}]
		entries = [entry("Kokoro", True, "up", "200", checks=checks)]
		line = services.pretty_lines(entries, 60, cap=cap())[0]
		self.assertIn("http://127.0.0.1:8880/health", line)

	def test_pretty_prints_only_the_services_box(self):
		entries = [entry("Ollama", True, "up", "200",
						 url="http://127.0.0.1:11434")]
		stdout = io.StringIO()
		with contextlib.redirect_stdout(stdout):
			services.print_pretty(entries, cap())
		out = stdout.getvalue()
		lines = out.splitlines()
		self.assertEqual(lines[0], "SERVICES")
		self.assertNotIn("STARRED SERVICES", out)
		self.assertNotIn("checked |", out)
		self.assertEqual(len(lines), 2)

	def test_pretty_colour_keeps_the_same_visible_text(self):
		entries = [entry("Ollama", True, "up", "200")]
		plain = services.pretty_lines(entries, 60, cap=cap())
		coloured = services.pretty_lines(entries, 60, cap=cap(level="true", plain=False))
		self.assertEqual(tui.strip_ansi(coloured[0]), plain[0])
		self.assertEqual(tui.display_width(coloured[0]), 56)


class ControlTest(unittest.TestCase):
	"""Start/stop prefers the config command and falls back to Docker."""

	def test_explicit_command_wins(self):
		target = service(start="do-start", checks=[
			{"type": "docker", "container": "box"}])
		self.assertEqual(services.control_command(target, "start"), ("do-start", True))

	def test_docker_fallback(self):
		target = service(checks=[{"type": "docker", "container": "box"}])
		self.assertEqual(services.control_command(target, "start"),
						 (["docker", "start", "box"], False))
		self.assertEqual(services.control_command(target, "stop"),
						 (["docker", "stop", "box"], False))

	def test_no_command_is_a_message_not_a_crash(self):
		self.assertEqual(services.control_command(service(), "stop"),
						 (None, "no stop command configured"))

	def test_control_service_reports_the_exit(self):
		target = service(start="do-start")
		runner = mock.Mock(return_value=result(0))
		self.assertIn("requested", services.control_service(target, "start", runner))
		runner.assert_called_once_with("do-start", timeout=services.CONTROL_TIMEOUT,
									   shell=True)

	def test_control_service_reports_failure(self):
		target = service(start="do-start")
		runner = mock.Mock(return_value=result(1, stderr="nope"))
		message = services.control_service(target, "start", runner)
		self.assertIn("failed", message)
		self.assertIn("nope", message)


class KeyTest(unittest.TestCase):
	"""Dashboard keys are pure mappings; scrolling stays inside the list."""

	def test_navigation_clamps(self):
		self.assertEqual(services._key_action("up", 0, 3), ("move", 0))
		self.assertEqual(services._key_action("down", 2, 3), ("move", 2))
		self.assertEqual(services._key_action("home", 2, 3), ("move", 0))
		self.assertEqual(services._key_action("end", 0, 3), ("move", 2))

	def test_actions_and_quit(self):
		self.assertEqual(services._key_action("enter", 1, 3), ("open", 1))
		self.assertEqual(services._key_action("s", 1, 3), ("start", 1))
		self.assertEqual(services._key_action("x", 1, 3), ("stop", 1))
		self.assertEqual(services._key_action("q", 1, 3), ("quit", 1))
		self.assertEqual(services._key_action("z", 1, 3), ("none", 1))


class DashboardTest(unittest.TestCase):
	"""The dashboard probes on start and on demand only, never on a timer."""

	class FakeScreen:
		def __init__(self, *args, **kwargs):
			self.written = []

		def __enter__(self):
			return self

		def __exit__(self, *exc):
			return False

		def size(self):
			return 100, 30

		def write(self, text):
			self.written.append(text)

		def flush(self):
			pass

	class FakeReader:
		def __init__(self, keys):
			self.keys = list(keys)

		def start(self):
			return self

		def stop(self):
			return self

		def wait(self, timeout=None):
			return self.keys.pop(0) if self.keys else "q"

		def poll(self):
			return None

	def drive(self, keys, entries):
		reader = self.FakeReader(keys)
		screen = self.FakeScreen()
		with mock.patch.object(services.tui, "Screen", return_value=screen), \
				mock.patch.object(services.tui.keys, "raw_mode",
								  contextlib.nullcontext), \
				mock.patch.object(services.tui.keys, "KeyReader",
								  return_value=reader):
			services.run_dashboard(services.Config([], False, ()), cap(), entries)
		return screen

	def test_start_up_does_not_probe_again(self):
		entries = [entry("Alpha", True, "up", "200")]
		with mock.patch.object(services, "gather",
							   side_effect=AssertionError("probed twice")):
			self.drive(["q"], entries)

	def test_refresh_is_deliberate(self):
		entries = [entry("Alpha", True, "up", "200")]
		fresh = [entry("Alpha", True, "down", "closed")]
		with mock.patch.object(services, "gather", return_value=fresh) as probe:
			self.drive(["r", "q"], entries)
		self.assertEqual(probe.call_count, 1)

	def test_start_reprobes_after_the_action(self):
		entries = [entry("Alpha", True, "down", "closed")]
		with mock.patch.object(services, "gather", return_value=entries) as probe, \
				mock.patch.object(services, "control_service",
								  return_value="start requested"):
			self.drive(["s", "q"], entries)
		self.assertEqual(probe.call_count, 1)

	def test_moving_never_probes(self):
		entries = [entry("Alpha", True, "up", "200"),
				   entry("Beta", True, "up", "200")]
		with mock.patch.object(services, "gather",
							   side_effect=AssertionError("probed while moving")):
			self.drive(["down", "up", "end", "home", "q"], entries)


class MainTest(unittest.TestCase):
	"""The CLI modes are thin around gather(), so they are cheap to pin."""

	def config_file(self):
		document = {"services": [{
			"name": "Alpha", "starred": True,
			"checks": [{"type": "port", "port": 1}]}]}
		handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
											encoding="utf-8")
		with handle:
			json.dump(document, handle)
		self.addCleanup(os.unlink, handle.name)
		return handle.name

	def test_print_returns_tsv_and_exit_zero(self):
		entries = [entry("Alpha", True, "up", "open")]
		stdout = io.StringIO()
		with mock.patch.object(services, "gather", return_value=entries), \
				mock.patch.dict(os.environ, clean_env(), clear=True), \
				contextlib.redirect_stdout(stdout):
			code = services.main(["--print", "--config", self.config_file()])
		self.assertEqual(code, 0)
		self.assertEqual(stdout.getvalue(), "Alpha\tup\topen\n")

	def test_missing_config_exits_one_with_one_line(self):
		stderr = io.StringIO()
		with mock.patch.dict(os.environ, clean_env(), clear=True), \
				contextlib.redirect_stderr(stderr):
			code = services.main(["--config", "definitely-not-here.json"])
		self.assertEqual(code, 1)
		self.assertIn("services.example.json", stderr.getvalue())


	def test_main_falls_back_to_the_beside_script_config(self):
		"""#nit: the path without a flag is still services.json beside it."""
		loaded = services.Config([], False, ())
		with mock.patch.object(services, "load_config",
							   return_value=loaded) as load, \
				mock.patch.object(services, "gather", return_value=[]), \
				mock.patch.dict(os.environ, clean_env(), clear=True), \
				contextlib.redirect_stdout(io.StringIO()):
			self.assertEqual(services.main(["--print"]), 0)
		self.assertEqual(load.call_args[0][0], services.CONFIG_FILE)


if __name__ == "__main__":
	unittest.main()
