"""Update the Pi checkout before importing the application or hardware drivers."""

import logging
import os
import subprocess
import sys
from urllib.parse import urlsplit


RESTART_MARKER = "HOME_SCREEN_STARTUP_SYNCED"
GIT_TIMEOUT_SECONDS = 30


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


def _log(message, level=logging.INFO):
    message = f"Startup sync: {message}"
    try:
        from app_logging import logger
        logger.log(level, message)
    except Exception as error:
        print(f"{message} (Datadog logging unavailable: {error})", file=sys.stderr, flush=True)


def sync_main(repo_dir):
    """Fast-forward a clean main checkout; return whether its commit changed."""
    try:
        if _git(repo_dir, "symbolic-ref", "--quiet", "--short", "HEAD") != "main":
            _log("not on main; starting the local checkout.")
            return False
        if _git(repo_dir, "status", "--porcelain", "--untracked-files=normal"):
            _log("local changes found; starting the local checkout.")
            return False

        previous_commit = _git(repo_dir, "rev-parse", "HEAD")
        origin_url = _git(repo_dir, "remote", "get-url", "origin")
        _git(repo_dir, "fetch", "--no-tags", _fetch_remote(origin_url),
             "refs/heads/main:refs/remotes/origin/main")
        _git(repo_dir, "merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", "origin/main")
        current_commit = _git(repo_dir, "rev-parse", "HEAD")
    except (OSError, subprocess.SubprocessError) as error:
        details = str(error)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            details += f"\n{error.stderr.strip()}"
        _log(f"update failed ({details}); starting the local checkout.", level=logging.ERROR)
        return False

    _log(f"running commit {current_commit[:12]}.")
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
