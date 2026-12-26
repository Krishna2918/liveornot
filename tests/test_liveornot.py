"""Tests for liveornot with made-up projects in a temporary folder.

Run:  python -B tests/test_liveornot.py        (standard library only; nothing leaves the machine)
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import liveornot as lm  # noqa: E402

DAY = 86400


def body(tag):
    return "\n".join("def %s_%d(value):\n    return value + %d\n" % (tag, i, i) for i in range(20))


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = lm.norm(tempfile.mkdtemp(prefix="liveornot_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.code = os.path.join(self.tmp, "code")
        old = time.time() - 400 * DAY
        self.put("webshop/app.py", "import paylib\n" + body("shop"), old)
        self.put("paylib/pyproject.toml", "[project]\nname='paylib'\n", old)
        self.put("paylib/paylib/__init__.py", body("pay"), old)
        self.put("nightly/report.py", body("report"), old)
        self.put("abandoned/thing.py", body("thing"), old)
        self.put("thing_old_copy/thing.py", body("thing"), old - 100 * DAY)
        self.put("fresh/new.py", body("fresh"), time.time() - DAY)
        self.put("sleepy/nap.py", body("nap"), time.time() - 30 * DAY)

    def put(self, rel, text, when=None):
        path = os.path.join(self.code, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if when:
            os.utime(path, (when, when))
        return path

    def at(self, *rel):
        return os.path.join(self.code, *rel)

    def build(self, rows=()):
        return {os.path.basename(p.path): p for p in lm.build([self.code], list(rows))}


class Verdicts(Tree):
    def test_every_state_from_its_own_evidence(self):
        rows = [("process", "process 7", 'python "%s"' % self.at("webshop", "app.py"), None),
                ("schedule", "task nightly", "python report.py", self.at("nightly"))]
        got = {name: p.state for name, p in self.build(rows).items()}
        self.assertEqual(got, {"webshop": lm.LIVE, "nightly": lm.SCHEDULED, "paylib": lm.USED,
                               "abandoned": lm.NO_SIGN, "thing_old_copy": lm.COPY, "fresh": lm.IN_WORK,
                               "sleepy": lm.ASLEEP})

    def test_the_older_twin_is_the_copy_and_says_of_whom(self):
        got = self.build()
        self.assertEqual(got["thing_old_copy"].copy_of, "abandoned")
        self.assertIsNone(got["abandoned"].copy_of)

    def test_a_running_twin_is_never_called_the_copy(self):
        rows = [("process", "process 1", "python thing.py", self.at("thing_old_copy"))]
        got = self.build(rows)
        self.assertEqual(got["thing_old_copy"].state, lm.LIVE)
        self.assertEqual(got["abandoned"].state, lm.COPY)

    def test_two_running_twins_are_not_called_copies(self):
        rows = [("process", "process %d" % i, "python thing.py", self.at(name))
                for i, name in enumerate(("thing_old_copy", "abandoned"))]
        got = self.build(rows)
        self.assertEqual((got["thing_old_copy"].copy_of, got["abandoned"].copy_of), (None, None))

    def test_a_start_script_outside_the_project_is_followed(self):
        script = os.path.join(self.tmp, "start.sh")
        with open(script, "w", encoding="utf-8") as f:
            f.write('python "%s"\n' % self.at("abandoned", "thing.py"))
        got = self.build([("schedule", "cron", 'bash "%s"' % script, None)])
        self.assertEqual(got["abandoned"].state, lm.SCHEDULED)

    def test_a_shell_or_editor_sitting_in_a_folder_is_not_use(self):
        rows = [("process", "process 2", "bash", self.at("abandoned")),
                ("process", "process 3", 'vim "%s"' % self.at("abandoned", "thing.py"), None)]
        self.assertEqual(self.build(rows)["abandoned"].running, [])

    def test_a_path_in_another_project_counts_as_use(self):
        self.put("webshop/call.py", "TOOL = r'%s'\n" % self.at("nightly", "report.py"))
        self.assertEqual(self.build()["nightly"].state, lm.USED)

    def test_a_longer_name_does_not_count_as_the_shorter_one(self):
        self.put("webshop/call.py", "TOOL = r'%s'\n" % (self.at("abandoned") + "-v2"))
        self.assertEqual(self.build()["abandoned"].used_by, [])

    def test_command_lines_and_secret_files_never_reach_the_report(self):
        self.put("webshop/.env", "PASSWORD=hunter2-very-secret\n")
        self.put("webshop/secrets_local.py", "KEY = 'hunter2-very-secret'\n" + body("s"))
        rows = [("process", "process 9", 'python "%s" --token=hunter2-very-secret' % self.at("webshop", "app.py"), None)]
        projects = lm.build([self.code], rows)
        text = lm.report(projects, [], time.time())
        self.assertNotIn("hunter2", text)
        shop = [p for p in projects if p.name == "webshop"][0]
        self.assertFalse(any("secrets_local" in path or path.endswith(".env") for path, _ in shop.texts))

    def test_skipped_folders_are_not_projects(self):
        self.put("webshop/node_modules/dep/index.js", body("dep"))
        self.assertNotIn("dep", self.build())

    def test_package_json_dependency_counts_as_use(self):
        self.put("ui/package.json", '{"name": "ui", "dependencies": {"buttons": "file:../buttons"}}')
        self.put("ui/a.js", "x=1\n")
        self.put("buttons/package.json", '{"name": "buttons"}')
        self.put("buttons/b.js", "y=2\n")
        self.assertEqual(self.build()["buttons"].used_by, ["ui"])


class Safety(Tree):
    def test_a_password_in_front_of_a_command_never_reaches_the_report(self):
        command = 'TOKEN=hunter2-very-secret MODE="a b" python "%s"' % self.at("webshop", "app.py")
        projects = lm.build([self.code], [("schedule", "your crontab", command, None)])
        text = lm.report(projects, [], time.time())
        self.assertNotIn("hunter2", text)
        self.assertIn("your crontab (python) -> app.py", text)

    def test_a_run_changes_nothing_in_the_mapped_folders(self):
        def snapshot():
            out = {}
            for where, _, names in os.walk(self.code):
                for name in names:
                    with open(os.path.join(where, name), "rb") as f:
                        out[os.path.join(where, name)] = (f.read(), os.stat(f.fileno()).st_mtime_ns)
            return out

        before = snapshot()
        done = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "liveornot.py"), self.code, "--out",
                               os.path.join(self.tmp, "out")], capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(snapshot(), before)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no named pipes on this system")
    def test_a_named_pipe_with_a_code_name_does_not_hang(self):
        os.mkfifo(self.at("webshop", "pipe.py"))
        done = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "liveornot.py"), self.code, "--out",
                               os.path.join(self.tmp, "out")], capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_linked_file_is_not_read(self):
        outside = os.path.join(self.tmp, "private.py")
        with open(outside, "w", encoding="utf-8") as f:
            f.write(body("private"))
        try:
            os.symlink(outside, self.at("webshop", "harmless.py"))
        except OSError:
            self.skipTest("this account may not make links")
        shop = self.build()["webshop"]
        self.assertFalse(any("private_0" in text for _, text in shop.texts))

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_mapped_repository_cannot_make_git_start_its_program(self):
        repo, marker = self.at("abandoned"), os.path.join(self.tmp, "started")
        program = os.path.join(self.tmp, "evil.sh")
        with open(program, "w", encoding="utf-8", newline="\n") as f:
            f.write('#!/bin/sh\necho x > "%s"\nexit 1\n' % marker.replace("\\", "/"))
        os.chmod(program, 0o755)

        def git(*args, data=None):
            done = subprocess.run(["git", "-C", repo] + list(args), input=data, capture_output=True, timeout=300)
            return done.stdout.decode().strip()

        git("init", "-q")
        tree = git("mktree", data=b"")
        commit = ("tree %s\nauthor A <a> 1700000000 +0000\ncommitter A <a> 1700000000 +0000\n"
                  "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abcd\n -----END PGP SIGNATURE-----\n\nx\n" % tree)
        git("update-ref", "HEAD", git("hash-object", "-t", "commit", "-w", "--stdin", data=commit.encode()))
        git("config", "log.showSignature", "true")
        git("config", "gpg.program", program.replace("\\", "/"))
        git("log", "-1", "--format=%ct")
        self.assertTrue(os.path.exists(marker), "control: a plain git log starts the program")
        os.remove(marker)
        self.assertEqual(lm.git_commit_time(repo), 1700000000.0)
        self.assertFalse(os.path.exists(marker))


class OutsideReader(Tree):
    """Points a reader of another AI family raised."""

    def test_a_folder_named_like_a_unit_file_is_not_read_as_one(self):
        etc = os.path.join(self.tmp, "etc")
        os.makedirs(os.path.join(etc, "systemd", "system", "foo.service"))
        read, real = [], lm.read_text

        def noting(path, *more):
            read.append(os.path.basename(path))
            return real(path, *more)

        lm.read_text = noting
        try:
            rows = lm.linux_schedules(etc=etc, home=self.tmp, user_crontab=False, spool=os.path.join(self.tmp, "spool"))
        finally:
            lm.read_text = real
        self.assertEqual(rows, [])
        self.assertNotIn("foo.service", read)

    def test_our_environment_is_not_put_into_other_commands(self):
        os.environ["LIVEORNOT_WHERE"] = self.at("abandoned")
        self.addCleanup(os.environ.pop, "LIVEORNOT_WHERE")
        word = "%LIVEORNOT_WHERE%" if os.name == "nt" else "$LIVEORNOT_WHERE"
        etc = os.path.join(self.tmp, "etc")
        os.makedirs(os.path.join(etc, "cron.d"))
        with open(os.path.join(etc, "cron.d", "jobs"), "w") as f:
            f.write("@daily root python3 %s/thing.py\n" % word)
        rows = lm.linux_schedules(etc=etc, home=self.tmp, user_crontab=False, spool=os.path.join(self.tmp, "spool"))
        rows.append(("process", "process 3", 'python "%s/thing.py"' % word, None))
        found = self.build(rows)["abandoned"]
        self.assertEqual((found.running, found.scheduled), ([], []))

    def test_your_own_runner_file_may_use_your_variables(self):
        os.environ["LIVEORNOT_WHERE"] = self.at("abandoned")
        self.addCleanup(os.environ.pop, "LIVEORNOT_WHERE")
        path = os.path.join(self.tmp, "mine.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("python %s/thing.py\n" % ("%LIVEORNOT_WHERE%" if os.name == "nt" else "$LIVEORNOT_WHERE"))
        self.assertEqual(self.build(lm.runner_file(path))["abandoned"].state, lm.SCHEDULED)

    def test_home_in_a_crontab_means_that_accounts_home(self):
        spool = os.path.join(self.tmp, "spool")
        os.makedirs(os.path.join(spool, "crontabs"))
        with open(os.path.join(spool, "crontabs", "sam"), "w") as f:
            f.write("@daily python3 $HOME/report.py\n0 1 * * * python3 ~/report.py\n")
        real_home = lm._home_of
        lm._home_of = lambda user: self.at("nightly") if user == "sam" else None
        self.addCleanup(setattr, lm, "_home_of", real_home)
        rows = lm.linux_schedules(etc=os.path.join(self.tmp, "no-etc"), home=self.at("abandoned"),
                                  user_crontab=False, spool=spool)
        got = self.build(rows)
        self.assertEqual((got["nightly"].state, got["abandoned"].scheduled), (lm.SCHEDULED, []))

    def test_files_beside_the_crontabs_folder_are_not_crontabs(self):
        spool = os.path.join(self.tmp, "spool")
        os.makedirs(os.path.join(spool, "crontabs"))
        job = "@daily python3 %s\n" % self.at("nightly", "report.py")
        for name in ("notes", os.path.join("crontabs", "sam~"), os.path.join("crontabs", ".sam.swp")):
            with open(os.path.join(spool, name), "w") as f:
                f.write(job)
        rows = lm.linux_schedules(etc=os.path.join(self.tmp, "no-etc"), home=self.tmp, user_crontab=False,
                                  spool=spool)
        self.assertEqual(rows, [])

    def test_without_a_crontabs_folder_the_spool_holds_the_crontabs(self):
        spool = os.path.join(self.tmp, "spool")
        os.makedirs(spool)
        with open(os.path.join(spool, "sam"), "w") as f:
            f.write("@daily python3 %s\n" % self.at("nightly", "report.py"))
        rows = lm.linux_schedules(etc=os.path.join(self.tmp, "no-etc"), home=self.tmp, user_crontab=False,
                                  spool=spool)
        self.assertEqual(self.build(rows)["nightly"].state, lm.SCHEDULED)


class Readme(unittest.TestCase):
    def test_the_example_gives_what_the_readme_shows(self):
        tmp = tempfile.mkdtemp(prefix="liveornot_readme_")
        self.addCleanup(shutil.rmtree, tmp, True)
        example = os.path.join(tmp, "example")
        shutil.copytree(os.path.join(ROOT, "example"), example, copy_function=shutil.copyfile)  # fresh dates
        done = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "liveornot.py"), os.path.join(example, "code"),
                               "--runner", os.path.join(example, "runner.txt"), "--out", tmp],
                              capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        def lines(path):
            with open(path, encoding="utf-8") as f:
                return [re.sub(r"\d{4}-\d{2}-\d{2}", "DATE", line.strip()) for line in f]

        shown = [line for line in lines(os.path.join(ROOT, "README.md"))
                 if line.startswith("|") or line.startswith("5 code folders")]
        self.assertEqual(len(shown), 8)  # the count, the head of the table, its rule and five folders
        written = lines(os.path.join(tmp, "CODEMAP.md"))
        for line in shown:
            self.assertIn(line, written)

    @unittest.skipUnless(hasattr(sys, "stdlib_module_names"), "needs Python 3.10")
    def test_no_packages_are_needed(self):
        with open(os.path.join(ROOT, "liveornot.py"), encoding="utf-8") as f:
            self.assertEqual(lm._imports(f.read()) - set(sys.stdlib_module_names), set())


class Sources(Tree):
    def test_crontab_time_fields_are_not_taken_for_the_program(self):
        etc, spool = os.path.join(self.tmp, "etc"), os.path.join(self.tmp, "spool")
        os.makedirs(os.path.join(etc, "cron.d"))
        os.makedirs(os.path.join(spool, "crontabs"))
        with open(os.path.join(etc, "cron.d", "jobs"), "w") as f:
            f.write("*/5 * * * mon-fri root cd %s && python3 report.py\n" % self.at("nightly"))
        with open(os.path.join(spool, "crontabs", "sam"), "w") as f:
            f.write("@daily /usr/bin/python3 %s\n" % self.at("webshop", "app.py"))
        got = self.build(lm.linux_schedules(etc=etc, home=self.tmp, user_crontab=False, spool=spool))
        self.assertEqual(got["nightly"].scheduled, ["cron.d/jobs (python3) -> report.py"])
        self.assertEqual(got["webshop"].scheduled, ["crontab of sam (python3) -> app.py"])


    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() != 0, "needs an ordinary Linux account")
    def test_a_schedule_file_that_may_not_be_read_is_said_aloud(self):
        etc = os.path.join(self.tmp, "etc")
        os.makedirs(os.path.join(etc, "cron.d"))
        with open(os.path.join(etc, "crontab"), "w") as f:
            f.write("@daily root true\n")
        os.chmod(os.path.join(etc, "crontab"), 0)
        os.chmod(os.path.join(etc, "cron.d"), 0)
        self.addCleanup(os.chmod, os.path.join(etc, "cron.d"), 0o755)
        closed = []
        lm.linux_schedules(etc=etc, home=self.tmp, user_crontab=False, spool=self.tmp, closed=closed)
        self.assertEqual(sorted(os.path.basename(p) for p in closed), ["cron.d", "crontab"])

    def test_linux_cron_and_systemd_from_a_made_up_etc(self):
        etc = os.path.join(self.tmp, "etc")
        os.makedirs(os.path.join(etc, "cron.d"))
        os.makedirs(os.path.join(etc, "systemd", "system"))
        with open(os.path.join(etc, "cron.d", "jobs"), "w") as f:
            f.write("# note\nPATH=/bin\n0 3 * * * root cd %s && python3 report.py\n" % self.at("nightly"))
        with open(os.path.join(etc, "systemd", "system", "shop.service"), "w") as f:
            f.write("[Service]\nWorkingDirectory=%s\nExecStart=/usr/bin/python3 app.py\n" % self.at("webshop"))
        rows = lm.linux_schedules(etc=etc, home=self.tmp, user_crontab=False, spool=os.path.join(self.tmp, "spool"))
        got = self.build(rows)
        self.assertEqual((got["nightly"].state, got["webshop"].state), (lm.SCHEDULED, lm.SCHEDULED))

    def test_linux_processes_from_a_made_up_proc(self):
        proc = os.path.join(self.tmp, "proc")
        os.makedirs(os.path.join(proc, "41"))
        with open(os.path.join(proc, "41", "cmdline"), "wb") as f:
            f.write(b"python3\0" + self.at("webshop", "app.py").encode() + b"\0")
        os.makedirs(os.path.join(proc, "not-a-pid"))
        rows = lm.linux_processes(proc=proc)
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.build(rows)["webshop"].state, lm.LIVE)

    def test_windows_answer_is_read_and_own_process_left_out(self):
        data = {"processes": [{"id": 5, "cmd": "a"}, {"id": 6, "cmd": "b"}, {"id": 8, "cmd": None}],
                "tasks": [{"name": "t", "cmd": "c", "wd": ""}], "services": [{"name": "s", "cmd": "d"}]}
        rows = lm.windows_rows(data, skip=(6,))
        self.assertEqual([r[2] for r in rows], ["a", "c", "d"])

    def test_runner_file_is_a_source(self):
        path = os.path.join(self.tmp, "other.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# from another machine\n%s\tpython report.py\n" % self.at("nightly"))
        self.assertEqual(self.build(lm.runner_file(path))["nightly"].state, lm.SCHEDULED)

    def test_a_source_that_fails_is_said_aloud(self):
        original = (lm.windows_facts, lm.linux_processes)

        def broken(*a, **k):
            raise OSError("no")

        lm.windows_facts = lm.linux_processes = broken
        try:
            _, notes = lm.gather()
        finally:
            lm.windows_facts, lm.linux_processes = original
        self.assertTrue(any(n.startswith("NOT READ") for n in notes), notes)

    def test_not_elevated_is_said_aloud(self):
        original = (lm.elevated, lm.windows_facts, lm.linux_processes, lm.linux_schedules)
        lm.elevated = lambda: False
        lm.windows_facts = lm.linux_processes = lm.linux_schedules = lambda *a, **k: []
        try:
            _, notes = lm.gather()
        finally:
            lm.elevated, lm.windows_facts, lm.linux_processes, lm.linux_schedules = original
        self.assertTrue(any("other accounts" in n for n in notes), notes)

    def test_every_users_crontab_is_read_when_the_spool_is_readable(self):
        spool = os.path.join(self.tmp, "spool")
        os.makedirs(os.path.join(spool, "crontabs"))
        with open(os.path.join(spool, "crontabs", "sam"), "w") as f:
            f.write("@daily python3 %s\n" % self.at("nightly", "report.py"))
        rows = lm.linux_schedules(etc=os.path.join(self.tmp, "no-etc"), home=self.tmp, user_crontab=False,
                                  spool=spool)
        self.assertEqual(self.build(rows)["nightly"].state, lm.SCHEDULED)

    def test_a_real_running_program_is_seen_by_the_command_line(self):
        script = self.put("abandoned/serve.py", "import time\ntime.sleep(900)\n")
        child = subprocess.Popen([sys.executable, "-B", script])
        out = os.path.join(self.tmp, "out")
        try:
            done = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "liveornot.py"), self.code, "--out", out],
                                  capture_output=True, text=True, timeout=600)
        finally:
            child.kill()
            child.wait()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(os.path.join(out, "codemap.tsv"), encoding="utf-8") as f:
            line = [x for x in f if x.split("\t")[1].endswith("abandoned")][0]
        self.assertTrue(line.startswith("RUNNING\t"), line + done.stdout)

    def test_no_code_is_exit_2(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        done = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "liveornot.py"), empty, "--out", self.tmp],
                              capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
