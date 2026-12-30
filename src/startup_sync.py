"""Update the Pi checkout before importing the application or hardware drivers."""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time
from urllib.parse import urlsplit


RESTART_MARKER = "HOME_SCREEN_STARTUP_SYNCED"
GIT_TIMEOUT_SECONDS = 30
DIAGNOSTIC_BUDGET_SECONDS = 6
PROBE_TIMEOUT_SECONDS = 2
DATADOG_TIMEOUT_SECONDS = 5
LOG_MODULE_DIR = Path(__file__).resolve().parent


def _read_text(filename):
    try:
        with open(filename) as stream:
            return stream.read(4096).strip()
    except OSError:
        return None


def _startup_identity():
    uptime = _read_text("/proc/uptime")
    uid = os.geteuid()
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = str(uid)
    return {
        "pid": os.getpid(), "ppid": os.getppid(), "uid": uid, "user": user,
        "uptime_seconds": uptime.split()[0] if uptime else None,
        "boot_id": _read_text("/proc/sys/kernel/random/boot_id"),
    }


def _probe(arguments, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": "diagnostic budget exhausted"}
    try:
        result = subprocess.run(arguments, capture_output=True, text=True,
                                timeout=min(PROBE_TIMEOUT_SECONDS, remaining))
        return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr[:2048]}
    except (OSError, subprocess.SubprocessError) as error:
        return {"error": str(error)}


def _ip_summary(arguments, fields, deadline):
    result = _probe(arguments, deadline)
    if result.get("returncode") != 0:
        return result
    try:
        return [{field: row[field] for field in fields if field in row}
                for row in json.loads(result["stdout"])]
    except (ValueError, TypeError):
        return {"error": "invalid JSON from ip command"}


def _network_diagnostics():
    deadline = time.monotonic() + DIAGNOSTIC_BUDGET_SECONDS
    resolver = _read_text("/etc/resolv.conf")
    result = {"resolver": [line for line in resolver.splitlines()
                           if line.split() and line.split()[0] in ("nameserver", "options")]
              if resolver is not None else {"error": "resolv.conf unavailable"}}
    result["interfaces"] = _ip_summary(["ip", "-j", "link", "show"], ("ifname", "operstate", "flags"), deadline)
    result["default_routes"] = _ip_summary(["ip", "-j", "route", "show", "default"], ("dev", "gateway", "dst"), deadline)
    result["dns"] = {}
    for hostname in ("github.com", "example.com"):
        lookup = _probe(["getent", "ahosts", hostname], deadline)
        if lookup.get("returncode") == 0:
            lookup = {"addresses": sorted({line.split()[0] for line in lookup["stdout"].splitlines() if line.split()})}
        result["dns"][hostname] = lookup
    return result


def _git(repo_dir, *arguments):
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=10")
    return subprocess.run(
        ["git", "-C", str(repo_dir), *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT_SECONDS,
        env=environment,
    ).stdout.strip()


def _fetch_remote(origin_url):
    # Public GitHub repositories can be read over HTTPS without unlocking SSH keys.
    ssh_prefix = "git@github.com:"
    if origin_url.startswith(ssh_prefix):
        return "https://github.com/" + origin_url[len(ssh_prefix):]
    parsed = urlsplit(origin_url)
    if parsed.scheme == "ssh" and parsed.hostname == "github.com":
        return "https://github.com/" + parsed.path.lstrip("/")
    return "origin"


def _send_to_datadog(level, message):
    # Isolate delivery: a stuck resolver must not hold the app's logging lock.
    return subprocess.run(
        [sys.executable, "-c", "import json,sys; from app_logging import logger; level,message=json.load(sys.stdin); logger.log(level,message)"],
        input=json.dumps([level, message]), cwd=LOG_MODULE_DIR,
        capture_output=True, text=True, check=True, timeout=DATADOG_TIMEOUT_SECONDS,
    )


def _log(message, level=logging.INFO):
    timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    message = f"Startup sync: {message} [time={timestamp} pid={os.getpid()}]"
    print(message, file=sys.stderr, flush=True)
    try:
        result = _send_to_datadog(level, message)
        if result.stderr:
            print(result.stderr, file=sys.stderr, flush=True)
    except Exception as error:
        details = str(error)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            details += f"\n{error.stderr[-4096:].strip()}"
        print(f"Startup sync: Datadog logging unavailable: {details}", file=sys.stderr, flush=True)


def sync_main(repo_dir):
    """Fast-forward a clean main checkout; return whether its commit changed."""
    started = time.monotonic()
    fetch_started = None
    fetch_seconds = None
    phase = "repository_check"
    _log("starting " + json.dumps(_startup_identity(), sort_keys=True))
    try:
        if _git(repo_dir, "symbolic-ref", "--quiet", "--short", "HEAD") != "main":
            _log("not on main; starting the local checkout.")
            return False
        if _git(repo_dir, "status", "--porcelain", "--untracked-files=normal"):
            _log("local changes found; starting the local checkout.")
            return False

        previous_commit = _git(repo_dir, "rev-parse", "HEAD")
        origin_url = _git(repo_dir, "remote", "get-url", "origin")
        phase = "fetch"
        fetch_started = time.monotonic()
        _git(repo_dir, "fetch", "--no-tags", _fetch_remote(origin_url),
             "refs/heads/main:refs/remotes/origin/main")
        fetch_seconds = round(time.monotonic() - fetch_started, 3)
        phase = "merge"
        _git(repo_dir, "merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", "origin/main")
        current_commit = _git(repo_dir, "rev-parse", "HEAD")
    except (OSError, subprocess.SubprocessError) as error:
        details = str(error)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            details += f"\n{error.stderr.strip()}"
        evidence = {"phase": phase, "elapsed_seconds": round(time.monotonic() - started, 3)}
        if phase == "fetch":
            evidence["fetch_seconds"] = round(time.monotonic() - fetch_started, 3)
            try:
                evidence["network"] = _network_diagnostics()
            except Exception as diagnostic_error:
                evidence["network"] = {"error": str(diagnostic_error)}
        _log(f"update failed ({details}); starting the local checkout. evidence="
             + json.dumps(evidence, sort_keys=True), level=logging.ERROR)
        return False

    _log(f"running commit {current_commit[:12]}. previous={previous_commit[:12]} "
         f"updated={current_commit != previous_commit} fetch_seconds={fetch_seconds} "
         f"elapsed_seconds={round(time.monotonic() - started, 3)}")
    return current_commit != previous_commit


def sync_on_startup(repo_dir):
    # Consume this flag so it only skips the immediate restart, not future starts.
    if os.environ.pop(RESTART_MARKER, None) == "1":
        return
    if sync_main(repo_dir):
        environment = os.environ.copy()
        environment[RESTART_MARKER] = "1"
        arguments = getattr(sys, "orig_argv", [sys.executable, *sys.argv])
        os.execve(sys.executable, arguments, environment)
