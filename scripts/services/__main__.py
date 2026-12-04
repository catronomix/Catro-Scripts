# Host Service Dashboard
"""
			HOST SERVICE DASHBOARD
			======================
Lists the services this host tends to run - host apps, repo launchers and
Docker containers - and checks each one through the definitions in the local,
gitignored `services.json` (copy `services.example.json` to start).

Checks (all stdlib, run in parallel across services, short timeouts):
	- http     GET a URL and expect a status (and optionally a body substring)
	- port     open a TCP connection
	- docker   `docker inspect` the container's state and health
	- process  match a running executable name (tasklist / pgrep)
	- command  run any shell command; exit 0 means up

A service is `up` when every check passes, `down` when any fails, and `warn`
when the checks disagree without a hard failure. Docker containers that are
running but absent from the config are appended when `docker.discover` is true.

The first column marks what a row is: `[ ]` a Docker container, `[*]` a starred
container, ` * ` a starred host service, and blank anything else.

Usage:
	python services.py                    # interactive dashboard (or a table when piped)
	python services.py --print            # TSV: name, state, detail for starred services
	python services.py --pretty           # themed box, rainbow-on-black starred shortlist
	python services.py --config PATH      # use another config file

The list is probed once on start; nothing re-checks on a timer. Press `r` to
re-probe deliberately (start/stop also re-probes the affected list).

TUI keys: up/down/j/k move, enter opens the URL, s starts, x stops, r refreshes,
q quits. Start/stop uses the service's `start`/`stop` commands when defined,
otherwise `docker start`/`docker stop` for its container.
"""

import argparse
import concurrent.futures
import json
import os
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass

import tui

from utils.paths import REPO_ROOT

SCRIPT_DIR = REPO_ROOT
CONFIG_FILE = os.path.join(SCRIPT_DIR, "services.json")
EXAMPLE_FILE = os.path.join(SCRIPT_DIR, "services.example.json")

DEFAULT_TIMEOUT = 2.0
MAX_WORKERS = 16
CONTROL_TIMEOUT = 20.0
DOCKER_TIMEOUT = 5.0
BLACK = "#000000"
RAINBOW_STEP = 9

CHECK_TYPES = ("http", "port", "docker", "process", "command")
STATES = ("up", "warn", "down")


class ConfigError(Exception):
	"""A config problem worth one clear message and exit 1."""


@dataclass(frozen=True)
class Config:
	services: list
	discover: bool
	exclude: tuple


@dataclass(frozen=True)
class CheckResult:
	state: str
	detail: str


@dataclass(frozen=True)
class ServiceResult:
	state: str
	detail: str
	checks: tuple


@dataclass(frozen=True)
class Entry:
	service: dict
	result: ServiceResult


@dataclass(frozen=True)
class CommandResult:
	returncode: "int | None"
	stdout: str
	stderr: str


def _capabilities(cap=None):
	"""The resolved capabilities, detecting once when a caller did not thread it."""
	return cap if cap is not None else tui.detect()


def _warn(text, cap=None):
	"""One warning line on stderr, in the house warn style."""
	print(tui.status("warn", text, cap=_capabilities(cap)), file=sys.stderr)


def _error(text, cap=None):
	"""One error line on stderr, in the house error style."""
	print(tui.status("error", text, cap=_capabilities(cap)), file=sys.stderr)


# --- config -----------------------------------------------------------------

def _text(value, field, default=""):
	"""A stripped string for `field`, or `default` when it is absent/blank."""
	if value is None:
		return default
	if not isinstance(value, str):
		raise ConfigError("{} must be a string".format(field))
	return value.strip() or default


def _timeout(check, field):
	"""The check timeout in seconds, defaults to DEFAULT_TIMEOUT."""
	value = check.get("timeout", DEFAULT_TIMEOUT)
	try:
		seconds = float(value)
	except (TypeError, ValueError):
		raise ConfigError("{} must be a number".format(field))
	if seconds <= 0:
		raise ConfigError("{} must be greater than zero".format(field))
	return seconds


def _normalise_check(raw, name, index):
	"""Validate one check dict; unknown keys are ignored, gaps are errors."""
	if not isinstance(raw, dict):
		raise ConfigError("service '{}' check {} must be an object"
						  .format(name, index + 1))
	kind = _text(raw.get("type"), "service '{}' check {} type"
				 .format(name, index + 1)).lower()
	if kind not in CHECK_TYPES:
		raise ConfigError("service '{}' check {} has unknown type '{}' (expected {})"
						  .format(name, index + 1, kind, ", ".join(CHECK_TYPES)))
	check = {"type": kind}
	prefix = "service '{}' check {} ({})".format(name, index + 1, kind)
	if kind == "http":
		check["url"] = _text(raw.get("url"), prefix + " url")
		if not check["url"]:
			raise ConfigError(prefix + " needs a url")
		expect = raw.get("expect", 200)
		if isinstance(expect, list):
			try:
				expect = [int(code) for code in expect]
			except (TypeError, ValueError):
				raise ConfigError(prefix + " expect must be a status or list of statuses")
		else:
			try:
				expect = int(expect)
			except (TypeError, ValueError):
				raise ConfigError(prefix + " expect must be a status or list of statuses")
		check["expect"] = expect
		check["contains"] = _text(raw.get("contains"), prefix + " contains")
		check["verify"] = bool(raw.get("verify", True))
		check["timeout"] = _timeout(raw, prefix + " timeout")
	elif kind == "port":
		host = _text(raw.get("host"), prefix + " host", "127.0.0.1")
		try:
			port = int(raw.get("port"))
		except (TypeError, ValueError):
			raise ConfigError(prefix + " needs an integer port")
		if not 0 < port < 65536:
			raise ConfigError(prefix + " port must be between 1 and 65535")
		check["host"] = host
		check["port"] = port
		check["timeout"] = _timeout(raw, prefix + " timeout")
	elif kind == "docker":
		check["container"] = _text(raw.get("container"), prefix + " container")
		if not check["container"]:
			raise ConfigError(prefix + " needs a container name")
		check["timeout"] = _timeout(raw, prefix + " timeout")
	elif kind == "process":
		check["name"] = _text(raw.get("name"), prefix + " name")
		if not check["name"]:
			raise ConfigError(prefix + " needs a process name")
		check["timeout"] = _timeout(raw, prefix + " timeout")
	else:
		check["command"] = _text(raw.get("command"), prefix + " command")
		if not check["command"]:
			raise ConfigError(prefix + " needs a command")
		check["timeout"] = _timeout(raw, prefix + " timeout")
	return check


def _normalise_service(raw, index, cap=None):
	"""Validate one service dict; returns None (with a warning) when unusable."""
	if not isinstance(raw, dict):
		_warn("service {} is not an object; skipped".format(index + 1), cap)
		return None
	name = _text(raw.get("name"), "service {} name".format(index + 1))
	if not name:
		_warn("service {} has no name; skipped".format(index + 1), cap)
		return None
	try:
		checks_raw = raw.get("checks")
		if not isinstance(checks_raw, list) or not checks_raw:
			raise ConfigError("service '{}' needs a non-empty checks list".format(name))
		checks = [_normalise_check(item, name, position)
				  for position, item in enumerate(checks_raw)]
		service = {
			"name": name,
			"group": _text(raw.get("group"), "service '{}' group".format(name), "other"),
			"starred": bool(raw.get("starred", False)),
			"url": _text(raw.get("url"), "service '{}' url".format(name)),
			"start": _text(raw.get("start"), "service '{}' start".format(name)),
			"stop": _text(raw.get("stop"), "service '{}' stop".format(name)),
			"checks": checks,
		}
	except ConfigError as e:
		_warn(str(e) + "; skipped", cap)
		return None
	return service


def load_config(path=CONFIG_FILE, cap=None):
	"""Read and validate `services.json`; a missing/invalid file raises ConfigError."""
	cap = _capabilities(cap)
	if not os.path.exists(path):
		raise ConfigError(
			"no service config at '{}'. Copy '{}' to '{}' and edit it."
			.format(path, EXAMPLE_FILE, path))
	try:
		with open(path, "r", encoding="utf-8") as handle:
			document = json.load(handle)
	except (OSError, ValueError) as e:
		raise ConfigError("cannot read '{}': {}".format(path, e))
	if not isinstance(document, dict):
		raise ConfigError("'{}' must contain a JSON object".format(path))

	raw_services = document.get("services")
	if not isinstance(raw_services, list):
		raise ConfigError("'{}' needs a 'services' list".format(path))

	services = []
	seen = set()
	for index, raw in enumerate(raw_services):
		service = _normalise_service(raw, index, cap)
		if service is None:
			continue
		key = service["name"].lower()
		if key in seen:
			_warn("duplicate service '{}'; later entry skipped".format(service["name"]), cap)
			continue
		seen.add(key)
		services.append(service)

	docker = document.get("docker", {})
	if docker is None:
		docker = {}
	if not isinstance(docker, dict):
		raise ConfigError("'docker' must be an object")
	exclude = docker.get("exclude", [])
	if not isinstance(exclude, list) or not all(isinstance(item, str) for item in exclude):
		raise ConfigError("'docker.exclude' must be a list of container names")

	return Config(services=services,
				  discover=bool(docker.get("discover", True)),
				  exclude=tuple(item.strip().lower() for item in exclude if item.strip()))


# --- checks -----------------------------------------------------------------

def run_command(command, timeout=5.0, shell=False):
	"""Bounded subprocess for a check; never raises, reports the failure text."""
	try:
		proc = subprocess.run(command, shell=shell, timeout=timeout,
							  stdin=subprocess.DEVNULL,
							  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	except subprocess.TimeoutExpired:
		return CommandResult(None, "", "timed out after {:g}s".format(timeout))
	except OSError as e:
		return CommandResult(None, "", str(e))
	stdout = proc.stdout.decode("utf-8", "replace") if proc.stdout else ""
	stderr = proc.stderr.decode("utf-8", "replace") if proc.stderr else ""
	return CommandResult(proc.returncode, stdout, stderr)


def _reason(result, fallback):
	"""Short human text for a failed command."""
	if result.stderr.strip():
		return result.stderr.strip().splitlines()[0][:120]
	if result.returncode is None:
		return fallback
	return "exit {}".format(result.returncode)


def check_http(check, runner=None):
	"""GET the URL and compare the status (and optional body substring)."""
	runner = runner or run_command
	url = check["url"]
	expect = check["expect"]
	timeout = check.get("timeout", DEFAULT_TIMEOUT)
	request = urllib.request.Request(url, headers={"User-Agent": "catro-services/1"})
	context = None
	if not check.get("verify", True):
		context = ssl._create_unverified_context()  # local self-signed services
	try:
		response = urllib.request.urlopen(request, timeout=timeout, context=context)
		code = response.getcode()
		body = response.read(4096).decode("utf-8", "replace") if check.get("contains") else ""
		response.close()
	except urllib.error.HTTPError as e:
		code = e.code
		body = e.read(4096).decode("utf-8", "replace") if check.get("contains") else ""
	except (urllib.error.URLError, OSError, ValueError) as e:
		reason = getattr(e, "reason", e)
		return CheckResult("down", "{} unreachable ({})".format(url, str(reason)[:80]))
	expected = expect if isinstance(expect, list) else [expect]
	if code not in expected:
		return CheckResult("down", "{} returned {} (expected {})"
						   .format(url, code, "/".join(str(item) for item in expected)))
	contains = check.get("contains")
	if contains and contains not in body:
		return CheckResult("down", "{} {} is missing {!r}".format(url, code, contains))
	return CheckResult("up", "{} {}".format(url, code))


def check_port(check, connect=None):
	"""Open a TCP connection; a refused or timed-out port is down."""
	connect = connect or socket.create_connection
	host = check["host"]
	port = check["port"]
	try:
		sock = connect((host, port), check.get("timeout", DEFAULT_TIMEOUT))
		sock.close()
	except (OSError, ValueError) as e:
		return CheckResult("down", "{}:{} closed ({})".format(host, port, str(e)[:60]))
	return CheckResult("up", "{}:{} open".format(host, port))


def check_docker(check, runner=None):
	"""`docker inspect` the container: running plus health is the whole check."""
	runner = runner or run_command
	container = check["container"]
	timeout = check.get("timeout", DOCKER_TIMEOUT)
	result = runner(["docker", "inspect", "--format",
					 "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}",
					 container], timeout=timeout)
	if result.returncode != 0:
		if result.returncode is None:
			return CheckResult("down", "docker unavailable ({})".format(_reason(result, "no docker")))
		reason = (result.stderr or "").lower()
		if "no such" in reason:
			return CheckResult("down", "container {} not found".format(container))
		return CheckResult("down", "docker inspect {} failed ({})"
						   .format(container, _reason(result, "unknown error")))
	status, _, health = result.stdout.strip().partition("|")
	status = status.strip().lower()
	health = health.strip().lower()
	if status != "running":
		return CheckResult("down", "container {} {}".format(container, status or "unknown"))
	if health in ("unhealthy", "starting"):
		return CheckResult("warn", "container {} running ({})".format(container, health))
	suffix = " healthy" if health == "healthy" else ""
	return CheckResult("up", "container {} running{}".format(container, suffix))


def check_process(check, runner=None):
	"""Match a running executable name with tasklist (Windows) or pgrep (POSIX)."""
	runner = runner or run_command
	name = check["name"]
	timeout = check.get("timeout", DEFAULT_TIMEOUT)
	if os.name == "nt":
		result = runner(["tasklist", "/FI", "IMAGENAME eq {}".format(name),
						 "/NH", "/FO", "CSV"], timeout=timeout)
		found = result.returncode == 0 and name.lower() in result.stdout.lower()
	else:
		pattern = name[:-4] if name.lower().endswith(".exe") else name
		result = runner(["pgrep", "-f", pattern], timeout=timeout)
		found = result.returncode == 0 and bool(result.stdout.strip())
	if found:
		return CheckResult("up", "process {} running".format(name))
	return CheckResult("down", "process {} not running".format(name))


def check_command(check, runner=None):
	"""Run a shell command; exit 0 is the documented 'up' contract."""
	runner = runner or run_command
	result = runner(check["command"], timeout=check.get("timeout", 10.0), shell=True)
	if result.returncode == 0:
		return CheckResult("up", "command ok")
	if result.returncode is None:
		return CheckResult("down", "command failed ({})".format(_reason(result, "no run")))
	return CheckResult("down", "command exit {}".format(result.returncode))


CHECKERS = {
	"http": check_http,
	"port": check_port,
	"docker": check_docker,
	"process": check_process,
	"command": check_command,
}


def evaluate_service(service):
	"""Run every configured check and fold them into one service state."""
	results = []
	for check in service["checks"]:
		checker = CHECKERS.get(check["type"])
		try:
			result = checker(check) if checker else CheckResult(
				"down", "unknown check type '{}'".format(check["type"]))
		except Exception as e:  # a broken check is data, not a crash
			result = CheckResult("down", "check error: {}".format(str(e)[:80]))
		results.append(result)
	states = [result.state for result in results]
	state = "down" if "down" in states else "warn" if "warn" in states else "up"
	worst = next((result for result in results if result.state == "down"), None)
	worst = worst or next((result for result in results if result.state == "warn"), None)
	worst = worst or results[0]
	detail = "; ".join(result.detail for result in results if result.detail) or worst.detail
	return ServiceResult(state, detail, tuple(results))


def _known_containers(services):
	"""Container names the config already covers, so discovery does not repeat them."""
	known = set()
	for service in services:
		known.add(service["name"].lower())
		for check in service["checks"]:
			if check["type"] == "docker":
				known.add(check["container"].lower())
	return known


def discover_docker(config, services):
	"""Running containers not named in the config, appended as dynamic services."""
	if not config.discover:
		return []
	result = run_command(["docker", "ps", "--format", "{{.Names}}\t{{.Image}}"],
						 timeout=DOCKER_TIMEOUT)
	if result.returncode != 0:
		return []
	known = _known_containers(services) | set(config.exclude)
	found = []
	for line in result.stdout.splitlines():
		name, _, image = line.partition("\t")
		name = name.strip()
		if not name or name.lower() in known:
			continue
		found.append({
			"name": name,
			"group": "other",
			"starred": False,
			"url": "",
			"start": "",
			"stop": "",
			"dynamic": True,
			"image": image.strip(),
			"checks": [{"type": "docker", "container": name}],
		})
	return sorted(found, key=lambda service: service["name"].lower())


def gather(config):
	"""Probe every configured service (plus discovered containers) in parallel."""
	services = list(config.services)
	services.extend(discover_docker(config, services))
	if not services:
		return []
	workers = max(1, min(MAX_WORKERS, len(services)))
	with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
		results = list(pool.map(evaluate_service, services))
	return [Entry(service, result) for service, result in zip(services, results)]


# --- formatting -------------------------------------------------------------

def starred(entries):
	"""The shortlist `--print` and `--pretty` report."""
	return [entry for entry in entries if entry.service.get("starred")]


def _counts(entries):
	"""(up, warn, down) totals for the summary lines."""
	states = [entry.result.state for entry in entries]
	return states.count("up"), states.count("warn"), states.count("down")


def is_docker(service):
	"""True when any check inspects a Docker container."""
	return any(check["type"] == "docker" for check in service["checks"])


def service_marker(service):
	"""The 3-cell first column.

	Brackets mean Docker (`[ ]`), a star means the shortlist (` * `), and a
	starred container fills its brackets (`[*]`); everything else is blank.
	"""
	if is_docker(service):
		return "[*]" if service.get("starred") else "[ ]"
	return " * " if service.get("starred") else "   "


def render_shortlist(entries, stream=None):
	"""One `name<TAB>state<TAB>detail` record per starred service."""
	stream = sys.stdout if stream is None else stream
	for entry in starred(entries):
		stream.write("{}\t{}\t{}\n".format(
			entry.service["name"], entry.result.state, entry.result.detail))


def rainbow_text(text, phase=0, cap=None):
	"""Rainbow foreground on black per character, cycling every RAINBOW_STEP.

	Spaces keep the black ground but get no foreground, so the block reads as
	one ribbon. Plain output and colour level `none` return the bare text: the
	rainbow is presentation, never data.
	"""
	cap = _capabilities(cap)
	text = str(text)
	if cap.plain or cap.level == "none":
		return text
	out = []
	hue = float(phase)
	for char in text:
		if char == " ":
			out.append(tui.style(char, bg=BLACK, cap=cap))
			continue
		red, green, blue = tui.hsv_to_rgb((hue % 360, 1.0, 1.0))
		out.append(tui.style(char, fg=tui.rgb_to_hex((red, green, blue)),
							 bg=BLACK, cap=cap))
		hue += RAINBOW_STEP
	return "".join(out)


def _pretty_width(entries, cap):
	"""The panel width: content-sized, clamped to the terminal and a sane floor."""
	longest = max([len("{}  {}  {}".format(
		entry.service["name"], entry.result.state, service_url(entry.service)))
		for entry in entries] + [0])
	wanted = max(48, longest + 8)
	if cap.width:
		wanted = min(wanted, cap.width)
	return max(24, wanted)


def pretty_lines(entries, width, cap=None):
	"""Aligned shortlist rows, each a rainbow ribbon on black when colour allows."""
	cap = _capabilities(cap)
	names = max([len(entry.service["name"]) for entry in entries] + [10])
	names = min(names, max(10, width // 3))
	cell = max(1, width - 4)
	lines = []
	for position, entry in enumerate(entries):
		row = "{:<{}}  {:<5}  {}".format(
			entry.service["name"], names, entry.result.state,
			service_url(entry.service))
		row = tui.truncate(row, cell)
		painted = rainbow_text(row, phase=position * 40, cap=cap)
		if not cap.plain and cap.level != "none":
			rest = cell - tui.display_width(painted)
			if rest > 0:
				painted += tui.style(" " * rest, bg=BLACK, cap=cap)
		else:
			painted = tui.pad(row, cell)
		lines.append(painted)
	return lines


def print_pretty(entries, cap):
	"""The themed SERVICES box around the rainbow-on-black starred shortlist."""
	chosen = starred(entries)
	if not chosen:
		print(tui.status("warn", "No starred services in the config.", cap=cap))
		return
	width = _pretty_width(chosen, cap)
	print(tui.panel("SERVICES", pretty_lines(chosen, width, cap),
					width=width, cap=cap))


def print_table(entries, cap):
	"""All services in the house table (TAB records when piped)."""
	up, warn, down = _counts(entries)
	if not cap.plain:
		print()
		print(tui.header("HOST SERVICES",
						 "{} checked | {} up | {} warn | {} down | {}"
						 .format(len(entries), up, warn, down,
								 time.strftime("%H:%M:%S")),
						 cap=cap))
		print()
	rows = [(service_marker(entry.service), entry.service["name"],
			 entry.service.get("group", ""), entry.result.state,
			 entry.result.detail) for entry in entries]
	tui.print_table(["", "SERVICE", "GROUP", "UP", "DETAIL"], rows, cap=cap)
	print(tui.section("Total services checked: {}".format(len(entries)), cap=cap))
	print()


# --- controls ---------------------------------------------------------------

def control_command(service, action):
	"""The (command, shell) pair start/stop should run, or (None, reason)."""
	command = service.get(action)
	if command:
		return command, True
	if action in ("start", "stop"):
		for check in service["checks"]:
			if check["type"] == "docker":
				return ["docker", action, check["container"]], False
	return None, "no {} command configured".format(action)


def control_service(service, action, runner=None):
	"""Run start/stop and return a one-line result message for the footer."""
	runner = runner or run_command
	command, shell = control_command(service, action)
	if command is None:
		return shell
	result = runner(command, timeout=CONTROL_TIMEOUT, shell=shell)
	if result.returncode == 0:
		return "{} requested: {}".format(action, service["name"])
	return "{} failed: {}".format(action, _reason(result, "no output"))


def service_url(service):
	"""The URL enter opens: the explicit one, else the first http check."""
	if service.get("url"):
		return service["url"]
	for check in service["checks"]:
		if check["type"] == "http":
			return check["url"]
	return ""


def open_service(service):
	"""Open the service URL in the default browser; returns a footer message."""
	url = service_url(service)
	if not url:
		return "no url for {}".format(service["name"])
	try:
		webbrowser.open(url)
	except Exception as e:
		return "cannot open {}: {}".format(url, e)
	return "opened {}".format(url)


# --- interactive dashboard --------------------------------------------------

def _frame(entries, selected, offset, message, cap, width, height, checked_at=None):
	"""The full-screen frame as a list of lines that fit `height`."""
	up, warn, down = _counts(entries)
	header = tui.header("HOST SERVICES",
						"{} services | {} up | {} warn | {} down | checked {}"
						.format(len(entries), up, warn, down,
								time.strftime("%H:%M:%S",
											  time.localtime(checked_at)) if checked_at
								else time.strftime("%H:%M:%S")),
						width=width, cap=cap).splitlines()
	footer = [tui.rule(width, cap=cap)]
	if message:
		footer.append(tui.status("info", message, cap=cap))
	footer.append(tui.style(
		"up/down move | enter open | s start | x stop | r refresh | q quit",
		fg="fg-muted", cap=cap))
	# render_table adds four chrome lines (top, header, separator, bottom).
	room = max(0, height - len(header) - len(footer) - 4)
	if selected < offset:
		offset = selected
	elif selected >= offset + room:
		offset = selected - room + 1
	offset = max(0, min(offset, max(0, len(entries) - room)))
	visible = entries[offset:offset + room]
	rows = []
	styles = []
	for position, entry in enumerate(visible):
		index = offset + position
		mark = ">" if index == selected else " "
		rows.append((mark + service_marker(entry.service), entry.service["name"],
					 entry.service.get("group", ""), entry.result.state,
					 entry.result.detail))
		styles.append({"fg": "fg-accent" if index == selected else "fg",
					   "bold": index == selected})
	table_cap = tui.Capabilities(level=cap.level, unicode=cap.unicode,
								 width=width, isatty=cap.isatty, plain=False,
								 reason=cap.reason)
	body = tui.render_table(["", "SERVICE", "GROUP", "UP", "DETAIL"], rows,
							row_styles=styles, cap=table_cap).splitlines()
	return header + body + footer


def _key_action(key, index, count):
	"""Map a key token to (action, new_index) for the dashboard."""
	if key in ("up", "k"):
		return "move", max(0, index - 1)
	if key in ("down", "j"):
		return "move", min(max(0, count - 1), index + 1)
	if key == "home":
		return "move", 0
	if key == "end":
		return "move", max(0, count - 1)
	if key == "pageup":
		return "move", max(0, index - 10)
	if key == "pagedown":
		return "move", min(max(0, count - 1), index + 10)
	if key == "enter":
		return "open", index
	if key == "s":
		return "start", index
	if key == "x":
		return "stop", index
	if key == "r":
		return "refresh", index
	if key in ("q", "esc", "ctrl-c"):
		return "quit", index
	return "none", index


def run_dashboard(config, cap, entries=None):
	"""Alternate-screen dashboard: navigate, open, start/stop, manual refresh.

	Nothing is re-probed on a timer: the list is gathered once on start and
	again only when the user asks (`r`, or after a start/stop), so arrow keys
	never wait behind a probe.
	"""
	cap = _capabilities(cap)
	entries = gather(config) if entries is None else list(entries)
	checked_at = time.time()
	selected = 0
	offset = 0
	message = ""
	screen = tui.Screen(sys.stdout)
	with screen, tui.keys.raw_mode():
		reader = tui.keys.KeyReader().start()
		try:
			dirty = True
			while True:
				width, height = screen.size()
				if dirty:
					lines = _frame(entries, selected, offset, message, cap,
								   width, height, checked_at)
					screen.write(tui.screen.CLEAR_HOME)
					screen.write("\n".join(lines[:height]) + "\n")
					screen.flush()
					dirty = False
				for key in tui.keys.drain(reader.poll,
										  first=reader.wait(0.10)):
					action, selected = _key_action(key, selected, len(entries))
					if action == "quit":
						return
					if action in ("open", "start", "stop") and entries:
						current = entries[selected].service
						if action == "open":
							message = open_service(current)
						else:
							message = control_service(current, action)
							entries = gather(config)
							checked_at = time.time()
							selected = min(selected, max(0, len(entries) - 1))
					elif action == "refresh":
						entries = gather(config)
						checked_at = time.time()
						selected = min(selected, max(0, len(entries) - 1))
						message = "refreshed"
					if action != "none":
						dirty = True
		finally:
			reader.stop()


# --- entrypoint -------------------------------------------------------------

def build_parser():
	"""Command-line interface; --help must work without a config or a tty."""
	parser = argparse.ArgumentParser(
		prog="services.py",
		description="Check and browse the host services defined in services.json.")
	parser.add_argument("--print", dest="shortlist", action="store_true",
						help="print name<TAB>state<TAB>detail for starred services")
	parser.add_argument("--pretty", action="store_true",
						help="print the starred shortlist in a themed rainbow box")
	# No default path here: the launcher's field hint must not carry an
	# absolute install path (#nit), and `main` resolves CONFIG_FILE itself.
	parser.add_argument("--config", default=None,
						help="config file (default: services.json beside this script)")
	return parser


def main(argv=None):
	"""Parse arguments, load the config and run the requested mode."""
	args = build_parser().parse_args(argv)
	tui.init_ansi()
	cap = tui.detect()
	try:
		config = load_config(args.config or CONFIG_FILE, cap)
	except ConfigError as e:
		_error(str(e), cap)
		return 1
	entries = gather(config)
	if args.shortlist:
		render_shortlist(entries)
		return 0
	if args.pretty:
		print_pretty(entries, cap)
		return 0
	interactive = cap.isatty and sys.stdin.isatty()
	if interactive:
		run_dashboard(config, cap, entries)
	else:
		print_table(entries, cap)
	return 0


if __name__ == "__main__":
	try:
		sys.exit(main())
	except KeyboardInterrupt:
		print()
		sys.exit(130)
	except BrokenPipeError:
		os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
		sys.exit(0)
