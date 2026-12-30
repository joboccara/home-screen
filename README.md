# Home screen

The Raspberry Pi runs the display through `src/rpi_launch.py`.

## Startup updates

Each time the launcher starts, it fetches `origin/main` and fast-forwards the
checkout before loading the application. When an update is applied, Python
restarts once to load the updated launcher too. A one-use environment flag
prevents that restart from checking for updates again.

This repository is public. When `origin` uses a GitHub SSH URL, startup updates
fetch the same repository over HTTPS, so they do not need an SSH key or its
passphrase. The saved `origin` URL is unchanged. Other remote URLs continue to use
`origin`.

Updates run only on a clean `main` branch. Local edits, untracked files, other
branches, and diverged commits are preserved. Ignored files such as
`src/app_secrets.py` and the virtual environment do not block updates.
An update that would overwrite an ignored local file is skipped.
If GitHub is unreachable or Git fails, the display starts from the local
checkout. Each Git command has a 30-second timeout and disables interactive
credential prompts. Startup messages use the application's Datadog logger
(`service:homescreen`), with errors marked accordingly. Messages are always
written to stderr first (captured by systemd when running as a service).
Datadog delivery uses the existing application logger in a separate process with
a five-second timeout, so unavailable DNS cannot block startup or hold the main
application's logging lock.

Every startup message includes a UTC timestamp and PID. The initial record adds
the parent PID, effective user/UID, Linux boot ID, and system uptime. Successful
checks include the previous/current commit, `updated=True` or `updated=False`,
and fetch/total duration, so a completed check can be distinguished from an
actual code update.

If fetching fails, the error record includes Git's stderr, the failed phase,
elapsed time, and one network snapshot: configured DNS servers/options,
interface link states, default routes, and system DNS lookups for `github.com`
and `example.com`. Commands share a six-second budget, with at most two seconds
per command. Missing tools or expired checks are recorded as unavailable and
the local application still starts. These checks use `ip` and `getent` on the Pi
and do not modify network configuration or retry the fetch.

To inspect records locally after a network failure:

```sh
journalctl -u YOUR_SCREEN_SERVICE --since "10 minutes ago" --no-pager
```

In Datadog, search for `service:homescreen "Startup sync"` and compare embedded
timestamps, PIDs, and boot IDs across attempts.

To enable this behavior on an existing Pi, install this change once:

```sh
cd /home/jonathan/projects/home-screen
git switch main
git pull --ff-only origin main
```

Then restart the existing screen service or reboot the Pi. Future service starts
and reboots pick up commits merged into `main`. Updates do not install Python or
system dependencies.
