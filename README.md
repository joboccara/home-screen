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
(`service:homescreen`), with errors marked accordingly. If the logger is
unavailable, messages fall back to stderr (captured by systemd when running as a
service).

To enable this behavior on an existing Pi, install this change once:

```sh
cd /home/jonathan/projects/home-screen
git switch main
git pull --ff-only origin main
```

Then restart the existing screen service or reboot the Pi. Future service starts
and reboots pick up commits merged into `main`. Updates do not install Python or
system dependencies.
