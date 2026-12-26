# liveornot

What it does: lists your code folders and shows for each whether anything still runs, schedules or uses it.

For whom: anyone whose computer or server has collected project folders over the years.

It reads the folders, the running processes and the schedulers, and writes one table that says for each folder
whether it is running, scheduled, used by another folder, a copy or showing no sign of life, and why. It changes
nothing in your folders.

One Python file, no packages. Linux and Windows.

This is the table for the made-up example that comes with it (the dates are those of your files):

5 code folders: 2 SCHEDULED, 1 USED, 1 IN WORK, 1 COPY.

| state | folder | lines | main language | last change | why |
|---|---|---|---|---|---|
| SCHEDULED | nightly-report | 33 | Python | 2026-12-25 | runner.txt line 3 (python) -> report.py |
| SCHEDULED | webshop | 117 | Python | 2026-12-25 | runner.txt line 2 (python) -> app.py |
| USED | paylib | 33 | Python | 2026-12-25 | used by webshop |
| IN WORK | try-out | 33 | Python | 2026-12-25 | - |
| COPY | webshop-old-copy | 81 | Python | 2026-12-25 | same files as webshop |

## Try it

Get this folder, open a terminal in it, and run (on Windows type `py` instead of `python3`):

    python3 liveornot.py example/code --runner example/runner.txt

Then open `CODEMAP.md`. It is written into the folder you are in, together with `codemap.tsv` (the same for a
spreadsheet); older ones are written over. `try-out` is IN WORK only because its file is new: left alone for
90 days it reads NO SIGN.

Then your own folders:

    python3 liveornot.py ~/projects
    py liveornot.py C:\code              (Windows)

Without administrator or root rights it cannot see what other accounts run, and the report says so.

## How it decides

The first line that fits wins:

- **RUNNING**: a process names a file in the folder (on Linux also: works from inside it).
- **SCHEDULED**: cron, systemd, a Windows task or service, or a line in your `--runner` file points into it.
- **USED**: another folder imports it (Python), depends on it (package.json) or names its path.
- **COPY**: most of its files are the same as another folder's, and nothing runs or uses it.
- **IN WORK / ASLEEP / NO SIGN**: by the last change (up to 7 days, up to 90, older; `--work-days`, `--sleep-days`).

A code folder is a folder directly under the one you name that holds code, or a folder up to three levels down
that has a project file (`.git`, `package.json`, `pyproject.toml` and the like).

`--runner FILE` adds your own source (another machine, pm2, CI): one command a line, or
`folder<TAB>command`, the folder counted from where the file lies.

## What it does NOT do

- **NO SIGN is not "safe to delete".** It cannot see containers, other machines, or things started by hand
  once a month. It does not read `/etc/cron.daily` and its siblings, or systemd units outside
  `/etc/systemd/system` and your own `~/.config/systemd/user`. On Windows it cannot see `python app.py`
  started from inside a folder without naming its path.
- A systemd unit file counts as SCHEDULED whether or not it is switched on.
- Its reading of cron and systemd is tested with made-up files only. What it may not read is listed as
  NOT READ at the end of the report.
- To ask the system it starts `crontab -l` (Linux), PowerShell (Windows) and `git log` in folders that are
  git repositories. It starts nothing else and deletes nothing.
- The report holds folder paths, the names of tasks and services and the names of programs, not command
  lines. Read it before you share it.
- Files whose names look like secrets are not opened. Links inside your folders are not followed.

## Others like this (read on their front pages, December 2026)

stale (MIT, macOS: work that exists only on this machine), gitscan (MIT: list of your repositories),
croncrow (MIT: finds scheduled jobs on servers). None of those pages says it joins folders to what runs them.

## Tests

    python3 tests/test_liveornot.py

Tried with Python 3.11 to 3.13 on Windows and 3.12 on Ubuntu. No third-party code is included. Licence: MIT.
