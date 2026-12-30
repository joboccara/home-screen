import json
import logging
import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import startup_sync


@pytest.fixture
def real_log_sender():
    return startup_sync._send_to_datadog


@pytest.fixture
def real_network_collector():
    return startup_sync._network_diagnostics


@pytest.fixture(autouse=True)
def network_snapshot(monkeypatch, real_network_collector):
    collect = Mock(return_value={"test": "network snapshot"})
    monkeypatch.setattr(startup_sync, "_network_diagnostics", collect)
    return collect


@pytest.fixture(autouse=True)
def datadog_logger(monkeypatch, real_log_sender):
    logger = Mock()

    def send(level, message):
        logger.log(level, message)
        return SimpleNamespace(stderr="")

    monkeypatch.setattr(startup_sync, "_send_to_datadog", send)
    return logger


@pytest.mark.parametrize("level", [logging.INFO, logging.ERROR])
def test_startup_logs_use_application_datadog_logger_and_stderr(datadog_logger, capsys, level):
    startup_sync._log("test message", level=level)
    datadog_logger.log.assert_called_once()
    actual_level, message = datadog_logger.log.call_args.args
    assert actual_level == level
    assert message.startswith("Startup sync: test message")
    assert "time=" in message
    assert f"pid={os.getpid()}" in message
    assert message in capsys.readouterr().err


def test_logging_failure_falls_back_to_stderr(datadog_logger, capsys):
    datadog_logger.log.side_effect = RuntimeError("logging failed")

    startup_sync._log("starting the local checkout.")

    assert "Startup sync: starting the local checkout." in capsys.readouterr().err


def test_missing_logging_configuration_falls_back_to_stderr(monkeypatch, capsys):
    monkeypatch.setattr(startup_sync, "_send_to_datadog", Mock(side_effect=ImportError("app_logging unavailable")))

    startup_sync._log("starting the local checkout.")

    assert "Startup sync: starting the local checkout." in capsys.readouterr().err


def test_datadog_delivery_uses_existing_logger_in_separate_process(monkeypatch, tmp_path, real_log_sender):
    (tmp_path / "app_logging.py").write_text(
        "import json\nclass Logger:\n    def log(self, level, message):\n"
        "        print(json.dumps([level, message]))\nlogger = Logger()\n")
    monkeypatch.setattr(startup_sync, "LOG_MODULE_DIR", tmp_path)

    result = real_log_sender(logging.ERROR, "diagnostic\nmessage with 'quotes'")

    assert json.loads(result.stdout) == [logging.ERROR, "diagnostic\nmessage with 'quotes'"]


def test_stuck_datadog_process_cannot_block_startup(monkeypatch, tmp_path, capsys, real_log_sender):
    (tmp_path / "app_logging.py").write_text("import time\ntime.sleep(30)\nlogger = None\n")
    monkeypatch.setattr(startup_sync, "LOG_MODULE_DIR", tmp_path)
    monkeypatch.setattr(startup_sync, "DATADOG_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(startup_sync, "_send_to_datadog", real_log_sender)

    started = time.monotonic()
    startup_sync._log("offline evidence")

    assert time.monotonic() - started < 2
    stderr = capsys.readouterr().err
    assert "Startup sync: offline evidence" in stderr
    assert "Datadog logging unavailable" in stderr


def test_datadog_child_import_failure_is_visible_locally(monkeypatch, tmp_path, capsys, real_log_sender):
    (tmp_path / "app_logging.py").write_text("raise RuntimeError('logger configuration missing')\n")
    monkeypatch.setattr(startup_sync, "LOG_MODULE_DIR", tmp_path)
    monkeypatch.setattr(startup_sync, "_send_to_datadog", real_log_sender)

    startup_sync._log("original startup evidence")

    stderr = capsys.readouterr().err
    assert "Startup sync: original startup evidence" in stderr
    assert "RuntimeError: logger configuration missing" in stderr


def test_local_log_is_written_before_attempting_remote_delivery(monkeypatch, capsys):
    local_messages = []

    def send(level, message):
        local_messages.append(capsys.readouterr().err)
        return SimpleNamespace(stderr="")

    monkeypatch.setattr(startup_sync, "_send_to_datadog", send)
    startup_sync._log("persist before delivery")
    assert "Startup sync: persist before delivery" in local_messages[0]


def test_diagnostic_probe_obeys_remaining_budget(monkeypatch):
    monkeypatch.setattr(startup_sync.time, "monotonic", lambda: 10)
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="ok", stderr=""))
    monkeypatch.setattr(subprocess, "run", run)

    assert startup_sync._probe(["getent", "ahosts", "github.com"], 10.25)["stdout"] == "ok"
    assert run.call_args.kwargs["timeout"] == 0.25
    run.reset_mock()
    assert "exhausted" in startup_sync._probe(["getent"], 9)["error"]
    run.assert_not_called()


@pytest.mark.parametrize("error", [FileNotFoundError("ip"), subprocess.TimeoutExpired("getent", 2)])
def test_missing_or_hung_diagnostic_tool_returns_evidence(monkeypatch, error):
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=error))
    assert "error" in startup_sync._probe(["getent", "ahosts", "github.com"], time.monotonic() + 6)


def test_network_snapshot_captures_dns_routes_and_link_state(monkeypatch, real_network_collector):
    monkeypatch.setattr(startup_sync, "_read_text", lambda name: "nameserver 192.0.2.1\nsearch private.example\noptions timeout:1")

    def probe(arguments, deadline):
        if arguments[:3] == ["ip", "-j", "link"]:
            stdout = json.dumps([{"ifname": "wlan0", "operstate": "UP", "flags": ["UP"], "address": "ignored-mac"}])
        elif arguments[0] == "ip":
            stdout = json.dumps([{"dst": "default", "dev": "wlan0", "gateway": "192.0.2.1"}])
        elif arguments[-1] == "github.com":
            return {"returncode": 2, "stdout": "", "stderr": "lookup failed"}
        else:
            stdout = "192.0.2.2 STREAM example.com\n192.0.2.2 DGRAM\n"
        return {"returncode": 0, "stdout": stdout, "stderr": ""}

    monkeypatch.setattr(startup_sync, "_probe", probe)
    snapshot = real_network_collector()

    assert snapshot["resolver"] == ["nameserver 192.0.2.1", "options timeout:1"]
    assert snapshot["interfaces"] == [{"ifname": "wlan0", "operstate": "UP", "flags": ["UP"]}]
    assert snapshot["default_routes"][0]["dev"] == "wlan0"
    assert snapshot["dns"]["github.com"]["returncode"] == 2
    assert snapshot["dns"]["example.com"]["addresses"] == ["192.0.2.2"]


def test_startup_identity_records_process_user_and_boot(monkeypatch):
    files = {"/proc/uptime": "123.4 50.0", "/proc/sys/kernel/random/boot_id": "test-boot"}
    monkeypatch.setattr(startup_sync, "_read_text", files.get)

    identity = startup_sync._startup_identity()

    assert identity["pid"] == os.getpid()
    assert identity["ppid"] == os.getppid()
    assert identity["uid"] == os.geteuid()
    assert identity["user"]
    assert identity["uptime_seconds"] == "123.4"
    assert identity["boot_id"] == "test-boot"


def test_fetch_failure_captures_network_evidence_once(monkeypatch, tmp_path, datadog_logger, network_snapshot):
    error = subprocess.CalledProcessError(128, ["git", "fetch"], stderr="Could not resolve host: github.com")
    git_command = Mock(side_effect=["main", "", "before", "https://github.com/joboccara/home-screen.git", error])
    monkeypatch.setattr(startup_sync, "_git", git_command)

    assert startup_sync.sync_main(tmp_path) is False

    network_snapshot.assert_called_once()
    assert git_command.call_count == 5
    level, message = datadog_logger.log.call_args.args
    assert level == logging.ERROR
    assert "Could not resolve host" in message
    assert '"phase": "fetch"' in message
    assert '"fetch_seconds":' in message
    assert '"test": "network snapshot"' in message


@pytest.mark.parametrize("current", ["before", "after"])
def test_success_distinguishes_check_from_update(monkeypatch, tmp_path, datadog_logger, network_snapshot, current):
    monkeypatch.setattr(startup_sync, "_git", Mock(side_effect=["main", "", "before", "origin-url", "", "", current]))

    assert startup_sync.sync_main(tmp_path) is (current != "before")

    message = datadog_logger.log.call_args.args[1]
    assert f"running commit {current}" in message
    assert "previous=before" in message
    assert f"updated={current != 'before'}" in message
    assert "fetch_seconds=" in message
    network_snapshot.assert_not_called()


@pytest.mark.parametrize("origin_url, fetch_remote", [
    ("git@github.com:joboccara/home-screen.git", "https://github.com/joboccara/home-screen.git"),
    ("ssh://git@github.com/joboccara/home-screen.git", "https://github.com/joboccara/home-screen.git"),
    ("ssh://git@github.com:22/joboccara/home-screen.git", "https://github.com/joboccara/home-screen.git"),
    ("https://github.com/joboccara/home-screen.git", "origin"),
    ("git@example.com:joboccara/home-screen.git", "origin"),
    ("/tmp/remote.git", "origin"),
])
def test_github_ssh_fetch_uses_https(origin_url, fetch_remote):
    assert startup_sync._fetch_remote(origin_url) == fetch_remote


def git(directory, *arguments):
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(directory), *arguments],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repositories(tmp_path):
    remote = tmp_path / "remote.git"
    author = tmp_path / "author"
    checkout = tmp_path / "pi"
    git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    git(tmp_path, "clone", str(remote), str(author))
    git(author, "config", "user.name", "Startup Sync Test")
    git(author, "config", "user.email", "test@example.com")
    (author / "app.txt").write_text("old version")
    (author / ".gitignore").write_text("app_secrets.py\n")
    git(author, "add", "app.txt", ".gitignore")
    git(author, "commit", "-m", "Initial version")
    git(author, "push", "origin", "main")
    git(tmp_path, "clone", str(remote), str(checkout))
    return remote, author, checkout


def publish_update(author):
    (author / "app.txt").write_text("new version")
    git(author, "commit", "-am", "Update app")
    git(author, "push", "origin", "main")


def test_fast_forwards_main_and_keeps_ignored_secrets(repositories):
    _, author, checkout = repositories
    (checkout / "app_secrets.py").write_text("local configuration")
    publish_update(author)

    assert startup_sync.sync_main(checkout) is True
    assert (checkout / "app.txt").read_text() == "new version"
    assert (checkout / "app_secrets.py").read_text() == "local configuration"
    assert git(checkout, "rev-parse", "HEAD") == git(author, "rev-parse", "HEAD")
    assert startup_sync.sync_main(checkout) is False


def test_github_ssh_origin_updates_without_ssh_credentials(repositories, monkeypatch):
    remote, author, checkout = repositories
    ssh_origin = "git@github.com:joboccara/home-screen.git"
    git(checkout, "remote", "set-url", "origin", ssh_origin)
    # Map HTTPS to a local repository so this exercises real Git without a network.
    git(checkout, "config", f"url.{remote}.insteadOf", "https://github.com/joboccara/home-screen.git")
    monkeypatch.setenv("GIT_SSH_COMMAND", "false")
    publish_update(author)

    assert startup_sync.sync_main(checkout) is True
    assert (checkout / "app.txt").read_text() == "new version"
    assert git(checkout, "config", "--get", "remote.origin.url") == ssh_origin


def test_upstream_cannot_overwrite_ignored_local_configuration(repositories):
    _, author, checkout = repositories
    previous_commit = git(checkout, "rev-parse", "HEAD")
    (checkout / "app_secrets.py").write_text("local configuration")
    (author / "app_secrets.py").write_text("upstream configuration")
    git(author, "add", "-f", "app_secrets.py")
    git(author, "commit", "-m", "Track configuration")
    git(author, "push", "origin", "main")

    assert startup_sync.sync_main(checkout) is False
    assert git(checkout, "rev-parse", "HEAD") == previous_commit
    assert (checkout / "app_secrets.py").read_text() == "local configuration"


@pytest.mark.parametrize("filename", ["app.txt", "untracked.txt"])
def test_local_changes_prevent_updates(repositories, filename):
    _, author, checkout = repositories
    previous_commit = git(checkout, "rev-parse", "HEAD")
    (checkout / filename).write_text("local work")
    publish_update(author)

    assert startup_sync.sync_main(checkout) is False
    assert git(checkout, "rev-parse", "HEAD") == previous_commit
    assert (checkout / filename).read_text() == "local work"


def test_feature_branch_is_not_updated(repositories):
    _, author, checkout = repositories
    git(checkout, "switch", "-c", "feature")
    publish_update(author)

    assert startup_sync.sync_main(checkout) is False
    assert git(checkout, "branch", "--show-current") == "feature"
    assert (checkout / "app.txt").read_text() == "old version"


def test_unreachable_remote_keeps_local_version(repositories, tmp_path):
    _, _, checkout = repositories
    git(checkout, "remote", "set-url", "origin", str(tmp_path / "missing.git"))

    assert startup_sync.sync_main(checkout) is False
    assert (checkout / "app.txt").read_text() == "old version"


def test_diverged_main_does_not_discard_local_commits(repositories):
    _, author, checkout = repositories
    git(checkout, "config", "user.name", "Startup Sync Test")
    git(checkout, "config", "user.email", "test@example.com")
    (checkout / "app.txt").write_text("local version")
    git(checkout, "commit", "-am", "Local commit")
    previous_commit = git(checkout, "rev-parse", "HEAD")
    publish_update(author)

    assert startup_sync.sync_main(checkout) is False
    assert git(checkout, "rev-parse", "HEAD") == previous_commit
    assert (checkout / "app.txt").read_text() == "local version"
    assert not (checkout / ".git" / "MERGE_HEAD").exists()


def test_update_restarts_same_interpreter_once(monkeypatch, tmp_path):
    monkeypatch.delenv(startup_sync.RESTART_MARKER, raising=False)
    monkeypatch.setattr(sys, "orig_argv", [sys.executable, "-u", "src/rpi_launch.py"], raising=False)
    sync = Mock(return_value=True)
    monkeypatch.setattr(startup_sync, "sync_main", sync)
    restart = Mock()
    monkeypatch.setattr(os, "execve", restart)

    startup_sync.sync_on_startup(tmp_path)

    interpreter, arguments, environment = restart.call_args.args
    assert interpreter == sys.executable
    assert arguments == [sys.executable, "-u", "src/rpi_launch.py"]
    assert environment[startup_sync.RESTART_MARKER] == "1"
    assert startup_sync.RESTART_MARKER not in os.environ

    # Simulate the restarted process: even another available update cannot loop.
    monkeypatch.setenv(startup_sync.RESTART_MARKER, environment[startup_sync.RESTART_MARKER])
    startup_sync.sync_on_startup(tmp_path)
    assert sync.call_count == 1
    assert restart.call_count == 1
    assert startup_sync.RESTART_MARKER not in os.environ

    # An independent future start must check for updates again.
    sync.return_value = False
    startup_sync.sync_on_startup(tmp_path)
    assert sync.call_count == 2
    assert restart.call_count == 1


@pytest.mark.parametrize("error", [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 30)])
def test_missing_git_or_timeout_keeps_startup_running(monkeypatch, tmp_path, datadog_logger, error):
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=error))
    assert startup_sync.sync_main(tmp_path) is False
    assert datadog_logger.log.call_args.args[0] == logging.ERROR


def test_failed_git_command_logs_stderr(monkeypatch, tmp_path, datadog_logger):
    error = subprocess.CalledProcessError(128, ["git", "fetch"], stderr="fatal: unable to access repository: certificate error\n")
    monkeypatch.setattr(startup_sync, "_git", Mock(side_effect=error))

    assert startup_sync.sync_main(tmp_path) is False

    assert "fatal: unable to access repository: certificate error" in datadog_logger.log.call_args.args[1]


def test_git_commands_are_bounded_and_noninteractive(monkeypatch, tmp_path):
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    run = Mock(return_value=Mock(stdout="main\n"))
    monkeypatch.setattr(subprocess, "run", run)

    assert startup_sync._git(tmp_path, "branch", "--show-current") == "main"
    assert run.call_args.args[0] == ["git", "-C", str(tmp_path), "branch", "--show-current"]
    assert run.call_args.kwargs["timeout"] == 30
    assert run.call_args.kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in run.call_args.kwargs["env"]["GIT_SSH_COMMAND"]
