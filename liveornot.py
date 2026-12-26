#!/usr/bin/env python3
"""liveornot - which of the code folders on this machine is running, used, copied, or showing no sign of life.

SPDX-License-Identifier: MIT

Standard library only, Windows and Linux. It reads; it writes only the two report files in --out.
It never starts, stops, moves or deletes anything, and never puts a command line into the report.

    python liveornot.py ~/projects            (or a Windows folder such as C:\\code)

Exit code: 0 report written; 2 nothing to map (no code folder found, or a bad argument).
"""
import argparse
import ast
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import warnings

LIVE, SCHEDULED, USED, COPY, IN_WORK, ASLEEP, NO_SIGN = (
    "RUNNING", "SCHEDULED", "USED", "COPY", "IN WORK", "ASLEEP", "NO SIGN")
ORDER = (LIVE, SCHEDULED, USED, IN_WORK, COPY, ASLEEP, NO_SIGN)

CODE_EXT = {".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript",
            ".ts": "TypeScript", ".tsx": "TypeScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
            ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".c": "C", ".h": "C", ".cpp": "C++", ".hpp": "C++",
            ".swift": "Swift", ".sh": "Shell", ".bash": "Shell", ".ps1": "PowerShell", ".psm1": "PowerShell",
            ".cmd": "Batch", ".bat": "Batch", ".vbs": "VBScript", ".pl": "Perl", ".r": "R", ".lua": "Lua"}
MARKERS = (".git", "pyproject.toml", "setup.py", "package.json", "requirements.txt", "Cargo.toml", "go.mod",
           "pom.xml", "build.gradle", "Gemfile", "composer.json", "Makefile")
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "env", "__pycache__", "site-packages", "dist", "build", "target",
             "vendor", "third_party", ".next", ".cache", "coverage", ".pytest_cache", ".mypy_cache", ".ruff_cache",
             ".tox", ".idea", ".vscode", ".ssh", "secrets", ".secrets", "vault"}
# Files whose names say they hold secrets are never opened.
SECRET_NAME = re.compile(r"(?i)(^\.env|\.env($|\.)|secret|credential|passw|token|\.key$|\.pem$|\.pfx$|id_rsa)")
WRAPPER_EXT = (".sh", ".bash", ".cmd", ".bat", ".ps1", ".vbs")
# A program of this kind merely sitting in a folder says nothing about the code being in use.
IDLE_PROGRAMS = {"bash", "sh", "zsh", "fish", "dash", "cmd", "powershell", "pwsh", "conhost", "tmux", "screen",
                 "vim", "nvim", "vi", "nano", "emacs", "less", "tail", "code", "explorer", "git", "sshd", "su", "sudo",
                 "windowsterminal", "openconsole", "mintty"}
COMMON_MODULES = {"main", "app", "utils", "util", "config", "test", "tests", "setup", "common", "core", "models",
                  "cli", "server", "client", "helpers", "settings", "index", "run", "conftest", "__init__", "__main__"}
MAX_FILE = 1_000_000
MAX_FILES = 5_000
TOKEN = re.compile(r'"([^"]*)"|\'([^\']*)\'|([^\s"\';|&<>()]+)')
ASSIGNMENTS = re.compile(r"""^\s*(?:[A-Za-z_]\w*=(?:"[^"]*"|'[^']*'|[^\s"';]*)(?:\s*;\s*|\s+))+""")
# The five time fields (or @daily and friends) in front of a crontab command.
CRON_WHEN = re.compile(r"^(?:@\w+|[\d*][\d*/,-]*\s+[\d*][\d*/,-]*\s+[\d*?LW][\d*?LW/,-]*\s+[\w*/,-]+\s+[\w*?#/,-]+)\s+")


def real(path):
    return os.path.realpath(os.path.expanduser(path))


def norm(path):
    """For comparing only: Windows does not care about letter case."""
    return os.path.normcase(real(path))


def under(child, parent):
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def read_text(path, limit=MAX_FILE):
    try:
        about = os.stat(path)
        if not stat.S_ISREG(about.st_mode) or about.st_size > limit:
            return None  # a named pipe or a device would make open() wait for ever
        with open(path, "rb") as f:
            raw = f.read(limit)
    except OSError:
        return None
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    return None if b"\0" in raw[:4096] else raw.decode("utf-8-sig", "replace")


# ---------------------------------------------------------------- finding the code folders

def _listing(path):
    try:
        with os.scandir(path) as it:
            return sorted(it, key=lambda e: e.name)
    except OSError:
        return []


def _is_dir(entry):
    """A real folder: links and Windows junctions are not followed (they would count one folder twice)."""
    try:
        if not entry.is_dir(follow_symlinks=False):
            return False
        return not (getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _has_code(path, depth=4):
    for e in _listing(path):
        if _is_dir(e):
            if depth and e.name not in SKIP_DIRS and _has_code(e.path, depth - 1):
                return True
        elif os.path.splitext(e.name)[1].lower() in CODE_EXT:
            return True
    return False


def discover(roots, depth=3):
    """A project is a folder with a project marker, or a folder directly under a root that holds code."""
    found = []

    def walk(path, level):
        entries = _listing(path)
        names = {e.name for e in entries}
        if level and (names & set(MARKERS) or level == 1) and _has_code(path):
            found.append(path)
        if level >= depth:
            return
        for e in entries:
            if e.name not in SKIP_DIRS and not e.name.startswith(".") and _is_dir(e):
                walk(e.path, level + 1)

    for root in roots:
        root = real(root)
        if {e.name for e in _listing(root)} & set(MARKERS):  # an unreadable root is empty, not a crash
            found.append(root)  # the root is itself a project
        walk(root, 0)
    return sorted(set(found))


class Project:
    def __init__(self, path):
        self.path, self.key = path, os.path.normcase(path)
        self.name = os.path.basename(path) or path
        self.files, self.lines, self.newest, self.truncated = 0, 0, 0.0, False
        self.langs, self.hashes, self.modules, self.package = {}, {}, set(), None
        self.imports, self.deps, self.texts = set(), set(), []
        self.running, self.scheduled, self.used_by, self.copy_of = [], [], [], None
        self.state, self.commit = NO_SIGN, None

    def evidence(self):
        out = self.running[:2] + self.scheduled[:2]
        if self.used_by:
            out.append("used by " + ", ".join(sorted(set(self.used_by))[:3]))
        if self.copy_of:
            out.append("same files as " + self.copy_of)
        return "; ".join(out)


def measure(project, others):
    """Read one project's own files. Folders that are projects of their own are left to them."""
    stack, root = [project.path], project.path
    for e in _listing(root):
        if _is_dir(e) and e.name not in SKIP_DIRS and os.path.isfile(os.path.join(e.path, "__init__.py")):
            project.modules.add(e.name)
    while stack:
        folder = stack.pop()
        for e in _listing(folder):
            if _is_dir(e):
                if e.name not in SKIP_DIRS and norm(e.path) not in others:
                    stack.append(e.path)
                continue
            ext = os.path.splitext(e.name)[1].lower()
            if e.is_symlink() or SECRET_NAME.search(e.name) or (ext not in CODE_EXT and e.name != "package.json"):
                continue  # a linked file may lead anywhere, also to a secret under a harmless name
            if project.files >= MAX_FILES:
                project.truncated = True
                return project
            text = read_text(e.path)
            if text is None:
                continue
            if e.name == "package.json":
                _package_json(project, folder, text)
                continue
            project.files += 1
            project.lines += text.count("\n") + 1
            project.langs[CODE_EXT[ext]] = project.langs.get(CODE_EXT[ext], 0) + 1
            try:
                project.newest = max(project.newest, e.stat().st_mtime)
            except OSError:
                pass
            body = "\n".join(line.rstrip() for line in text.splitlines()).strip()
            if len(body) >= 120:
                project.hashes[hashlib.sha1(body.encode("utf-8", "replace")).hexdigest()] = len(body)
            project.texts.append((e.path, text))
            if ext == ".py":
                if folder == root and e.name[:-3] not in COMMON_MODULES:
                    project.modules.add(e.name[:-3])
                project.imports |= _imports(text)
    return project


def _imports(text):
    try:
        with warnings.catch_warnings():  # other people's code may warn; that is not our news
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return set()
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module.split(".")[0])
    return out


def _package_json(project, folder, text):
    try:
        data = json.loads(text)
        if folder == project.path:
            project.package = data.get("name") if isinstance(data.get("name"), str) else None
        for key in ("dependencies", "devDependencies", "peerDependencies"):
            project.deps |= set(data.get(key) or {})
    except (ValueError, TypeError, AttributeError):
        pass


# ---------------------------------------------------------------- what runs and what is scheduled
# Every source gives rows: (kind, label, command, working folder or None[, home of the account it runs as]).
# kind "own" is a command in which this account's variables mean what they say (your runner file, Windows tasks and
# services). "schedule" and "process" rows never get our variables, so these cannot point them somewhere else. In a
# schedule row only ~ and $HOME are opened out, to the home of the account the job runs as; process rows stay as they are.

HOME_WORD = re.compile(r"""\$\{HOME\}|\$HOME(?![A-Za-z0-9_])|(?<![^\s=:"'])~(?=/|\s|["']|$)""")
LEFTOVERS = ("~", ".bak", ".swp", ".orig", ".rpmsave", ".rpmnew", ".dpkg-old", ".dpkg-dist", ".dpkg-new")


def _at_home(text, home):
    """~ and $HOME of the account a job runs as."""
    return HOME_WORD.sub(lambda _: home, text) if home and text else text


def _home_of(user):
    """That account's home folder, or None when it cannot be told."""
    try:
        import pwd
        return pwd.getpwnam(user).pw_dir
    except (ImportError, KeyError):
        return None


def _cron_files(folder):
    """The files cron itself would take: no editor or package leftovers."""
    return [e for e in _listing(folder)
            if not _is_dir(e) and not e.name.startswith(".") and not e.name.endswith(LEFTOVERS)]


def _program(command):
    """The program's own name. Leading NAME=value words are skipped: they can hold a password."""
    command = ASSIGNMENTS.sub("", command or "", count=1)
    m = TOKEN.search(command)
    first = next((g for g in m.groups() if g), "") if m else ""
    base = re.split(r"[\\/]", first)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def linux_processes(proc="/proc", skip=()):
    rows = []
    for pid in os.listdir(proc):
        if not pid.isdigit() or int(pid) in skip:
            continue
        try:
            with open(os.path.join(proc, pid, "cmdline"), "rb") as f:
                parts = f.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        parts = [p for p in parts if p]
        if not parts:
            continue
        try:
            cwd = os.readlink(os.path.join(proc, pid, "cwd"))
        except OSError:
            cwd = None
        rows.append(("process", "process %s" % pid, " ".join('"%s"' % p if " " in p else p for p in parts), cwd))
    return rows


def _closed(path):
    """It is there, but this account may not read it."""
    try:
        if os.path.isdir(path):
            os.scandir(path).close()
        else:
            open(path, "rb").close()
    except PermissionError:
        return True
    except OSError:
        pass
    return False


def linux_schedules(etc="/etc", home=None, user_crontab=True, spool="/var/spool/cron", closed=None):
    home = home or os.path.expanduser("~")
    rows = []
    closed = [] if closed is None else closed  # what could not be read, for the report
    # every user's crontab, readable as root only: Debian keeps them in spool/crontabs, Red Hat in spool itself
    users = os.path.join(spool, "crontabs")
    users = users if os.path.isdir(users) else spool
    closed += [p for p in (os.path.join(etc, "crontab"), os.path.join(etc, "cron.d"), users,
                           os.path.join(etc, "systemd", "system")) if _closed(p)]
    crontabs = [(os.path.join(etc, "crontab"), "crontab", None)]  # None: a user name follows the time
    crontabs += [(e.path, "cron.d/" + e.name, None) for e in _cron_files(os.path.join(etc, "cron.d"))]
    crontabs += [(e.path, "crontab of " + e.name, e.name) for e in _cron_files(users)]
    texts = [(label, read_text(path) or "", user) for path, label, user in crontabs]
    if user_crontab and shutil.which("crontab"):
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=20)
        if done.returncode == 0:
            texts.append(("your crontab", done.stdout, ""))  # "": this account
        elif "no crontab for" not in done.stderr:
            closed.append("your own crontab, asked with crontab -l")
    for label, text, user in texts:
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or re.match(r"^[A-Za-z_]\w*\s*=", line):
                continue
            owner = user
            when = CRON_WHEN.match(line)
            if when:  # keep the command only, so the report names the program and not the time fields
                line = line[when.end():]
                if user is None:
                    parts = line.split(None, 1)
                    owner, line = (parts[0], parts[1]) if len(parts) == 2 else ("", "")
            where = home if owner == "" else _home_of(owner or "root")
            line = _at_home(line, where)
            moved = re.search(r"\bcd\s+(\"[^\"]+\"|[^\s;&]+)\s*(&&|;)", line)
            if moved and moved.start() == 0:
                line = line[moved.end():].strip()
            rows.append(("schedule", label, line, moved.group(1).strip('"') if moved else None, where))
    for folder in (os.path.join(etc, "systemd", "system"), os.path.join(home, ".config", "systemd", "user")):
        for e in _listing(folder):
            if not e.name.endswith(".service") or _is_dir(e):
                continue
            text = read_text(e.path) or ""
            wd = re.search(r"(?m)^\s*WorkingDirectory\s*=\s*-?(.+?)\s*$", text)
            user = re.search(r"(?m)^\s*User\s*=\s*(\S+)", text)
            where = home if folder.startswith(home + os.sep + ".config") else _home_of(user.group(1) if user else "root")
            for m in re.finditer(r"(?m)^\s*ExecStart\w*\s*=\s*[-@+!:]*(.+?)\s*$", text):
                rows.append(("schedule", "systemd " + e.name, _at_home(m.group(1), where),
                             _at_home(wd.group(1), where) if wd else None, where))
    return rows


WINDOWS_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$p = @(Get-CimInstance Win32_Process | ForEach-Object { @{ id = $_.ProcessId; cmd = $_.CommandLine } })
$t = @(Get-ScheduledTask | Where-Object { $_.State -ne 'Disabled' } | ForEach-Object { $n = $_.TaskName
  foreach ($a in $_.Actions) { if ($a.Execute) { @{ name = $n; cmd = ('"' + $a.Execute.Trim('"') + '" ' + $a.Arguments); wd = $a.WorkingDirectory } } } })
$s = @(Get-CimInstance Win32_Service | Where-Object { $_.StartMode -ne 'Disabled' } | ForEach-Object { @{ name = $_.Name; cmd = $_.PathName } })
ConvertTo-Json -Compress -Depth 4 @{ processes = $p; tasks = $t; services = $s }
"""


def windows_rows(data, skip=()):
    rows = []
    for p in data.get("processes") or []:
        if p.get("cmd") and p.get("id") not in skip:
            rows.append(("process", "process %s" % p["id"], p["cmd"], None))
    for key, word in (("tasks", "task "), ("services", "service ")):
        for t in data.get(key) or []:
            if t.get("cmd"):
                wd = os.path.expandvars(t["wd"]) if t.get("wd") else None
                rows.append(("own", word + str(t.get("name")), t["cmd"], wd))
    return rows


def windows_facts(skip=()):
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_PS],
                          capture_output=True, timeout=90)
    if done.returncode != 0:
        raise OSError("PowerShell could not list processes and tasks")
    return windows_rows(json.loads(done.stdout.decode("utf-8-sig", "replace")), skip)


def runner_file(path):
    """Your own source: one command a line, optionally 'working folder<TAB>command' (another machine, pm2, CI)."""
    rows = []
    for n, line in enumerate((read_text(path) or "").splitlines(), 1):
        if line.strip() and not line.startswith("#"):
            wd, sep, command = line.partition("\t")
            folder = os.path.join(os.path.dirname(os.path.abspath(path)), wd) if sep and wd else None
            rows.append(("own", "%s line %d" % (os.path.basename(path), n), command if sep else wd, folder))
    return rows


def elevated():
    if os.name == "nt":
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def gather(extra=()):
    """-> (rows, notes). A source that fails is said aloud: 'not looked' must never read as 'not running'."""
    rows, notes = [], []
    mine = (os.getpid(), os.getppid())
    closed = []
    sources = ([("Windows processes, tasks and services", lambda: windows_facts(mine))] if os.name == "nt" else
               [("running processes", lambda: linux_processes(skip=mine)),
                ("cron and systemd", lambda: linux_schedules(closed=closed))])
    sources += [("runner file " + os.path.basename(p), lambda p=p: runner_file(p)) for p in extra]
    for label, read in sources:
        try:
            got = read()
            rows += got
            notes.append("read: %s (%d lines)" % (label, len(got)))
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            notes.append("NOT READ: %s (%s)" % (label, type(e).__name__))
    notes += ["NOT READ: %s (no permission or no answer)" % path for path in closed]
    if not elevated():
        notes.append("NOT READ: what other accounts run (start as administrator or root to see it all)")
    return rows, notes


def files_named(command, cwd, own=False):
    """The existing files and folders a command names. Variables are filled in only for our own commands."""
    out = []
    for groups in TOKEN.findall(command or ""):
        token = next((g for g in groups if g), "")
        if token.startswith("-") and "=" in token:
            token = token.split("=", 1)[1]
        if not token or token.startswith("-") or len(token) > 1000 or "\0" in token:
            continue
        if own:
            token = os.path.expandvars(os.path.expanduser(token))
        if not os.path.isabs(token):
            if not cwd:
                continue
            token = os.path.join(cwd, token)
        if os.path.exists(token):
            out.append(token)
    return out


def owner_of(path, projects):
    """The deepest project that holds the path."""
    path, best = norm(path), None
    for p in projects:
        if under(path, p.key) and (best is None or len(p.key) > len(best.key)):
            best = p
    return best


def attach(rows, projects):
    for kind, label, command, cwd, *rest in rows:
        program, own, home = _program(command), kind == "own", rest[0] if rest else None
        hits = {}
        for path in files_named(command, cwd, own):
            hits.setdefault(path, path)
            # a start script outside the project that points into it
            if path.lower().endswith(WRAPPER_EXT) and os.path.isfile(path) and not SECRET_NAME.search(path):
                script = _at_home(read_text(path, 200_000) or "", home)
                for inner in files_named(script, os.path.dirname(path), own):
                    hits.setdefault(inner, path)
        if cwd and program not in IDLE_PROGRAMS and os.path.isdir(cwd):
            hits.setdefault(cwd, cwd)
        if kind == "process" and program in IDLE_PROGRAMS - {"bash", "sh", "cmd", "powershell", "pwsh"}:
            continue  # an editor with a file open is not the file running
        for path in hits:
            project = owner_of(path, projects)
            if project:
                shown = os.path.relpath(real(path), project.path)
                if shown == "." and any(owner_of(other, projects) is project and norm(other) != project.key
                                        for other in hits):
                    continue  # a file in the folder is already named
                text = "%s (%s) -> %s" % (label, program or "?", "this folder" if shown == "." else shown)
                bucket = project.running if kind == "process" else project.scheduled
                if text not in bucket:
                    bucket.append(text)


# ---------------------------------------------------------------- who uses whom, who is a copy

def link_uses(projects):
    providers = {}
    for p in projects:
        for module in p.modules:
            providers.setdefault(module, []).append(p)
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    packages = {p.package: p for p in projects if p.package}
    for p in projects:
        for module in p.imports - p.modules - set(stdlib) - COMMON_MODULES:
            owners = providers.get(module, [])
            if len(owners) == 1 and owners[0] is not p:
                owners[0].used_by.append(p.name)
        for dep in p.deps:
            if dep in packages and packages[dep] is not p:
                packages[dep].used_by.append(p.name)
        seen = re.sub(r"\\+", "/", "\n".join(text for _, text in p.texts).lower())
        for target in projects:
            if target is p or under(p.key, target.key) or under(target.key, p.key):
                continue
            full = target.path.replace("\\", "/").lower()
            relative = "../%s/" % os.path.basename(target.path).lower()
            if relative in seen or (full in seen and re.search(re.escape(full) + r"(?![\w.-])", seen)):
                target.used_by.append(p.name)


def _strength(p):
    return (bool(p.running), bool(p.scheduled), bool(p.used_by), p.newest, len(p.hashes), p.path)


def find_copies(projects, share=0.6, least=600):
    with_files = [p for p in projects if p.hashes]
    for i, a in enumerate(with_files):
        for b in with_files[i + 1:]:
            common = a.hashes.keys() & b.hashes.keys()
            if not common or len(common) < share * min(len(a.hashes), len(b.hashes)):
                continue
            if sum(a.hashes[h] for h in common) < least:
                continue
            weak, strong = sorted((a, b), key=_strength)
            if not (weak.running or weak.scheduled or weak.used_by) and not weak.copy_of:
                weak.copy_of = strong.name


def git_commit_time(path):
    if not os.path.isdir(os.path.join(path, ".git")) or not shutil.which("git"):
        return None
    # A repository's own config can name programs for git to start. Switch off the two that "git log" reaches.
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false",
                               "-C", path, "log", "-1", "--format=%ct"],
                              capture_output=True, text=True, timeout=20, env=env)
        return float(done.stdout.strip()) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def judge(p, now, work_days, sleep_days):
    age = (now - max(p.newest, p.commit or 0)) / 86400
    if p.running:
        return LIVE
    if p.scheduled:
        return SCHEDULED
    if p.used_by:
        return USED
    if p.copy_of:
        return COPY
    if age <= work_days:
        return IN_WORK
    return ASLEEP if age <= sleep_days else NO_SIGN


# ---------------------------------------------------------------- report

def cell(text):
    return re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(text))).replace("|", "/").strip()


def report(projects, notes, now, base=None):
    count = {s: sum(p.state == s for p in projects) for s in ORDER}
    out = ["# Code map, %s UTC" % dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
           "%d code folders: %s." % (len(projects), ", ".join("%d %s" % (count[s], s) for s in ORDER if count[s])),
           "NO SIGN means this run found nothing that runs or uses it. It is not permission to delete.", "",
           *(["Folders are shown under %s" % cell(base), ""] if base else []),
           "| state | folder | lines | main language | last change | why |", "|---|---|---|---|---|---|"]
    for p in sorted(projects, key=lambda p: (ORDER.index(p.state), p.path)):
        lang = max(p.langs, key=p.langs.get) if p.langs else "-"
        last = dt.date.fromtimestamp(max(p.newest, p.commit or 0)).isoformat() if p.newest or p.commit else "-"
        shown = os.path.relpath(p.path, base) if base and under(p.key, os.path.normcase(base)) else p.path
        out.append("| %s | %s | %d%s | %s | %s | %s |" % (p.state, cell(shown), p.lines, "+" if p.truncated else "",
                                                         lang, last, cell(p.evidence()) or "-"))
    return "\n".join(out + ["", "## What was looked at"] + ["- " + cell(n) for n in notes]) + "\n"


def build(roots, rows, now=None, work_days=7, sleep_days=90):
    now = now or time.time()
    projects = [Project(p) for p in discover(roots)]
    keys = {p.key for p in projects}
    for p in projects:
        measure(p, keys - {p.key})
        p.commit = git_commit_time(p.path)
    attach(rows, projects)
    link_uses(projects)
    find_copies(projects)
    for p in projects:
        p.state = judge(p, now, work_days, sleep_days)
    return projects


def common_base(roots):
    try:
        return os.path.commonpath([real(r) for r in roots])
    except ValueError:  # different drives
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="liveornot", description=__doc__.split("\n")[0])
    ap.add_argument("roots", nargs="+", help="folders that hold your code")
    ap.add_argument("--out", default=".", help="where CODEMAP.md and codemap.tsv go (default: here)")
    ap.add_argument("--runner", action="append", default=[], help="extra commands file (see README); repeatable")
    ap.add_argument("--work-days", type=int, default=7, help="changed this recently = IN WORK")
    ap.add_argument("--sleep-days", type=int, default=90, help="changed this recently = ASLEEP, else NO SIGN")
    args = ap.parse_args(argv)
    for root in args.roots:
        if not os.path.isdir(os.path.expanduser(root)):
            ap.error("not a folder: %s" % root)
    for path in args.runner:
        if not os.path.isfile(path):
            ap.error("no such runner file: %s" % path)
    rows, notes = gather(args.runner)
    now = time.time()
    projects = build(args.roots, rows, now, args.work_days, args.sleep_days)
    if not projects:
        print("liveornot: no code folder found under %s" % ", ".join(args.roots))
        return 2
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "CODEMAP.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(report(projects, notes, now, common_base(args.roots)))
    with open(os.path.join(args.out, "codemap.tsv"), "w", encoding="utf-8", newline="\n") as f:
        f.write("state\tfolder\tfiles\tlines\twhy\n")
        for p in projects:
            f.write("\t".join([p.state, cell(p.path), str(p.files), str(p.lines), cell(p.evidence())]) + "\n")
    print("liveornot: %d code folders -> %s" % (len(projects), os.path.join(args.out, "CODEMAP.md")))
    for n in notes:
        if n.startswith("NOT READ"):
            print("liveornot: " + n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
