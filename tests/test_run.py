"""Tests for the runner that don't need a virtual machine."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runner"))

import network
import run
from guide import Check, load
from machine import MachineError
from session import Ran, SessionError

HERE = Path(__file__).resolve().parent


class FakeMachine:
    """Stands in for a blank machine. `broken` holds the names of what goes wrong."""

    broken = ()
    failed = []  # The failed services, each time someone looks

    def __init__(self, image, ports=()):
        self.outside = {port: port for port in ports}
        self.running, self.gone = True, False

    def __enter__(self):
        if "start" in self.broken:
            raise MachineError("it won't start")
        return self

    def __exit__(self, *_):
        self.gone = "delete" not in self.broken

    def wait_for_login(self):
        pass

    wait_for_setup = wait_for_login

    def wait_for_services(self):
        return "running"

    def console(self):
        return "| the console"

    def login(self, *_):
        return []

    def hold_updates(self):
        pass

    def failed_services(self):
        return self.failed.pop(0) if self.failed else []

    def service_log(self, name):
        if "log" in self.broken:
            raise subprocess.TimeoutExpired("ssh", 60)
        return f"{name} says why"

    def run(self, command, timeout=60):
        return SimpleNamespace(returncode=0, stdout="debian 13\n", stderr="")

    def restart(self):
        if "restart" in self.broken:
            raise MachineError("no login within 300 seconds")
        if "restart and stop" in self.broken:
            self.running = False
            raise MachineError("the machine stopped by itself, code 1")


class FakeSession:
    broken = {}  # Part of a command, and what happens to it

    def __init__(self, command):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def run(self, command, prompts, limit):
        for part, what in self.broken.items():
            if part in command:
                if isinstance(what, list):  # One for each time it comes up
                    what = what.pop(0)
                if isinstance(what, BaseException):
                    raise what
                return what
        return Ran("fine at 203.0.113.9\n::error::x\n##[add-mask]x", 0.1, 0)


class RunTests(unittest.TestCase):
    def go(self, machine=(), session=None, check=None, reachable=None, guide="works", here=network.WORKS, inside=network.WORKS):
        def fake_check(machine, wanted):
            problem = (check or {}).get(wanted.name)
            if isinstance(problem, Exception):
                raise problem
            return {"name": wanted.name, "command": wanted.run, "after_restart": wanted.after_restart, "passed": problem is None,
                    "problem": problem, "output": "", "seconds": 0}

        FakeMachine.broken, FakeSession.broken = machine, session or {}
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as printed, \
                mock.patch.object(run, "Machine", FakeMachine), mock.patch.object(run, "Session", FakeSession), \
                mock.patch.object(run, "do_check", fake_check), mock.patch.object(run, "leftovers", lambda: []), \
                mock.patch.object(network, "from_here", lambda url: here), \
                mock.patch.object(network, "from_inside", lambda machine, url: inside), \
                mock.patch.object(run, "prove_reachable", mock.Mock(side_effect=reachable)):
            log = run.Log(Path(folder) / "log.txt")
            result = run.test("debian-13", HERE / "guides" / guide, log, image=("image", "abc123"))
            log.close()
            self.printed = printed.getvalue()
        return result

    def test_a_pass_records_everything(self):
        result = self.go()
        self.assertEqual((result["outcome"], result["failure"], result["outage"], result["first_try"]), ("pass", None, None, None))
        self.assertEqual(result["image"]["checksum"], "abc123")
        self.assertEqual(len(result["version"]["guide.md"]), 64)
        by_name = {s["name"]: s for s in result["steps"]}
        self.assertEqual(by_name["Skip this on Debian"]["status"], "other system")
        self.assertEqual(by_name["Skip this on Ubuntu"]["status"], "pass")
        self.assertEqual(sum(len(s["checks"]) for s in result["steps"]), 6)

    def test_nothing_private_and_no_github_commands_get_out(self):
        result = self.go()
        for text in (self.printed, json.dumps(result)):
            self.assertNotIn("203.0.113.9", text)
        self.go(session={"mkdir": SessionError("broken\n  ::error::x ##[error]x")})
        # GitHub starts a new line at a bare \r too, and so does splitlines()
        for printed in (self.printed, run.harmless("::a\n  ::b\n\n::c\r::d")):
            self.assertFalse([line for line in printed.splitlines() if line.lstrip().startswith("::") or "##[" in line])
        with mock.patch.object(FakeMachine, "failed", [[], ["wg@203.0.113.9.service"]]):
            result = self.go(session={"mkdir": Ran("x" * 490 + " 203.0.113.9", 1, 1, [], "it ended with error code 1")})
        for text in (self.printed, json.dumps(result), run.summary(result)):
            self.assertNotIn("203.0", text)

    def test_a_failed_command_names_its_step(self):
        result = self.go(session={"apt install": Ran("E: no such package", 1, 100, [], "it ended with error code 100")})
        self.assertEqual(result["outcome"], "fail")
        self.assertEqual(result["failure"]["step"], "Install a firewall")
        self.assertEqual(result["failure"]["output"], "E: no such package")
        self.assertEqual(result["failure"]["steps_not_run"], 3)

    def test_a_failed_command_is_in_the_report(self):
        result = self.go(session={"apt install": Ran("E: no such package", 1, 100, [], "it ended with error code 100")})
        line = (HERE / "guides" / "works" / "guide.md").read_text().splitlines()[result["failure"]["line"] - 1]
        self.assertEqual((line, result["failure"]["command"]), ("sudo apt install ufw cowsay",) * 2)
        page, log = run.summary(result), self.printed.split("Result: FAIL")[1]
        for sentence in (
            f'It broke at the step "Install a firewall", at the command on line {result["failure"]["line"]} of guide.md.',
            "It ended with error code 100.", "3 steps after it didn't run.",
        ):
            self.assertIn(sentence, log)
            self.assertIn(run.literal(sentence), page)
        for text in ("$ sudo apt install ufw cowsay", "E: no such package"):
            self.assertIn(text, log)
            self.assertIn(f"```text\n{text}\n```", page)
        self.assertLess(page.index("no such package"), page.index("| Step |"))  # What broke comes first

    def test_a_failed_check_names_its_step(self):
        result = self.go(check={"You can still log in": "it ended with error code 255"})
        self.assertEqual((result["outcome"], result["failure"]["check"]), ("fail", "You can still log in"))
        self.assertIn("```text\n$ true\n```", run.summary(result))
        result = self.go(check={"The page is back after a restart": "gone"})
        self.assertEqual((result["outcome"], result["failure"]["step"]), ("fail", "Put a page online"))
        self.assertIn('at the check "The page is back after a restart" after the restart.', self.printed)

    def test_every_check_that_failed_is_in_the_report(self):
        result = self.go(check={"You can still log in": "no", "Other ports are blocked": "it can be reached"})
        self.assertEqual(result["failure"]["check"], "You can still log in")
        self.assertEqual(result["failure"]["also_failed"], [{"check": "Other ports are blocked", "problem": "it can be reached"}])
        self.assertIn('The check "Other ports are blocked" failed too: it can be reached.', self.printed)

    def test_a_service_says_why_it_failed(self):
        said = 'Job for caddy.service failed.\nSee "systemctl status caddy.service" and "journalctl -xeu caddy.service" for details.'
        session = {"enable --now": Ran(said, 1, 1, [], "it ended with error code 1")}
        result = self.go(session=session)
        self.assertEqual(result["failure"]["service_logs"], {"caddy.service": "caddy.service says why"})
        for report in (run.summary(result), self.printed):
            self.assertIn("caddy.service says why", report)
        # Not being able to find out doesn't change who's to blame
        result = self.go(session=session, machine=["log"])
        self.assertEqual((result["outcome"], result["failure"]["service_logs"]), ("fail", {}))

    def test_a_service_that_died_later_says_why_too(self):
        # One of them had already failed on the blank machine
        with mock.patch.object(FakeMachine, "failed", [["old.service"], ["old.service", "practice.service"]]):
            result = self.go(check={"The page loads from outside": "it didn't load"})
        self.assertEqual(result["failure"]["service_logs"], {"practice.service": "practice.service says why"})

    def test_nothing_in_a_failure_turns_into_formatting(self):
        problem = "waiting for an answer: '<img src=x> [click](https://example.com) @someone | *now*'"
        page = run.summary(self.go(session={"apt install": Ran("", 1, None, [], problem)}))
        self.assertIn(r"\<img src\=x\> \[click\]\(https\:\/\/example\.com\) \@someone \| \*now\*", page)

    def test_a_long_output_keeps_both_ends(self):
        said = "\n".join(["<title>Not your page</title>", *["x"] * 100, "y" * 5000, "E: the reason"])
        report = run.summary(self.go(session={"apt install": Ran(said, 1, 1, [], "it ended with error code 1")}))
        self.assertIn("Not your page", report)
        self.assertIn("E: the reason", report)
        self.assertIn("lines left out here", report)
        self.assertLess(len(report), 3000)

    def test_the_log_has_what_the_report_leaves_out(self):
        long = "\n".join(f"line {n}." for n in range(100))
        failed = Ran("Job for a.service failed.", 1, 1, [], "it ended with error code 1")
        with mock.patch.object(FakeMachine, "service_log", lambda self, name: long):
            report = run.summary(self.go(session={"mkdir": failed}))
        self.assertNotIn("line 50.", report)
        self.assertIn("line 50.", self.printed)
        with mock.patch.object(FakeMachine, "console", lambda self: long):
            report = run.summary(self.go(machine=["restart"]))
        self.assertNotIn("line 50.", report)
        self.assertIn("line 50.", self.printed)

    def test_a_blocked_port_check_blames_the_guide_once_it_has_run(self):
        def outcome(start=None, inside=(True, True), outside=b""):
            listener = mock.MagicMock()
            listener.__enter__.return_value.answers_inside.side_effect = inside
            listener.__enter__.side_effect = start
            with mock.patch.object(run, "Listener", return_value=listener), \
                    mock.patch.object(run, "from_outside", return_value=outside):
                return run.check_blocked_port(None, Check("a", "b", blocked_port=8080))[0]

        self.assertIsNone(outcome())
        self.assertIn("can be reached", outcome(outside=b"word"))
        self.assertIn("doesn't answer", outcome(inside=(False,)))
        self.assertIn("stopped answering", outcome(inside=(True, False)))
        self.assertIn("in use", outcome(start=run.NoListener("in use")))

    def test_a_slow_run_isnt_the_guides_fault(self):
        with mock.patch.object(run, "WHOLE_RUN", 0):
            result = self.go(session={"mkdir": Ran("", 0, None, [], "it ran for 0 seconds, and it didn't finish")})
        self.assertEqual((result["outcome"], result["failure"], result["outage"]["kind"]), ("outage", None, "machine"))

    def test_a_stopped_run_still_has_a_result(self):
        for stop in (KeyboardInterrupt(), SystemExit(143)):
            result = self.go(session={"mkdir": stop})
            self.assertEqual((result["outcome"], result["outage"]["kind"], result["first_try"]), ("outage", "stopped", None))

    def test_trouble_with_the_test_itself_isnt_the_guides_fault(self):
        for trouble in (
            {"machine": ["start"]}, {"machine": ["restart and stop"]}, {"machine": ["delete"]},
            {"session": {"mkdir": SessionError("no prompt")}}, {"session": {"mkdir": ZeroDivisionError("a bug")}},
            {"check": {"Other ports are blocked": MachineError("can't tell")}}, {"reachable": MachineError("no")},
        ):
            with self.subTest(trouble):
                result = self.go(**trouble)
                self.assertEqual((result["outcome"], result["failure"], result["first_try"]), ("outage", None, None))
                self.assertTrue(result["outage"]["problem"])

    def test_a_network_failure_gets_one_more_try(self):
        broken = Ran("Error: Failed to fetch https://deb.debian.org/x  503  Service Unavailable", 1, 100, [], "it ended with error code 100")
        result = self.go(session={"apt install": [broken, Ran("", 1, 0)]})
        self.assertEqual((result["outcome"], result["network"]), ("pass", []))
        self.assertEqual(result["first_try"]["outage"]["step"], "Install a firewall")
        result["second_check"] = "success"
        self.assertIn("## PASS", run.summary(result))
        self.assertIn("second try", run.summary(result))

        result = self.go(session={"apt install": [broken, broken]})
        self.assertEqual((result["outcome"], result["failure"]), ("outage", None))
        self.assertEqual((result["outage"]["kind"], result["outage"]["step"]), ("download", "Install a firewall"))
        self.assertIn("503", result["outage"]["problem"])
        self.assertIn("## OUTAGE", run.summary(result))
        self.assertIn("Result: OUTAGE", self.printed)

        # The second try decides, even if it breaks in another way
        wrong = Ran("E: Unable to locate package ufw", 1, 100, [], "it ended with error code 100")
        self.assertEqual(self.go(session={"apt install": [broken, wrong]})["outcome"], "fail")
        result = self.go(session={"apt install": [broken, SessionError("gone")]})
        self.assertEqual((result["outcome"], result["outage"]["kind"]), ("outage", "machine"))

    def test_an_ordinary_failure_gets_no_second_try(self):
        wrong = Ran("E: Unable to locate package ufw", 1, 100, [], "it ended with error code 100")
        self.assertIsNone(self.go(session={"apt install": wrong})["first_try"])

    def test_a_source_that_was_missed_earlier_explains_a_later_failure(self):
        said = "W: Failed to fetch https://deb.debian.org/InRelease  Could not connect to deb.debian.org:443"
        session = lambda: {"apt update": Ran(said, 1, 0), "apt install": Ran("E: Unable to locate package ufw", 1, 100, [], "code 100")}
        result = self.go(session=session(), here=network.DOWN)
        self.assertEqual((result["outcome"], result["outage"]["step"]), ("outage", "Install a firewall"))
        # The server is fine, so it's the guide that cut the machine off
        result = self.go(session=session(), inside=network.DOWN)
        self.assertEqual((result["outcome"], result["first_try"]["outcome"]), ("fail", "fail"))
        self.assertEqual(result["network"][0]["tried"][0]["inside"], network.DOWN)
        # A guide that works anyway still passes
        self.assertEqual(self.go(session={"apt update": Ran(said, 1, 0)}, here=network.DOWN)["outcome"], "pass")

    def test_the_image_gets_one_more_try_too(self):
        def fetched(*what):
            with mock.patch.object(run, "fetch_image", mock.Mock(side_effect=what)) as fetch, tempfile.TemporaryDirectory() as folder, \
                    contextlib.redirect_stdout(io.StringIO()), mock.patch.object(run, "attempt", mock.Mock(return_value={
                        "outcome": "pass", "failure": None, "outage": None, "network": [], "steps": []})):
                log = run.Log(Path(folder) / "log.txt")
                result = run.test("debian-13", HERE / "guides" / "works", log)
                log.close()
                return result, fetch.call_count

        result, tries = fetched(MachineError("gone"), ("image", "abc123"))
        self.assertEqual((result["outcome"], tries), ("pass", 2))
        result, tries = fetched(MachineError("gone"), MachineError("still gone"))
        self.assertEqual((result["outcome"], result["outage"]["kind"], tries), ("outage", "download", 2))

    def test_a_guide_that_switches_the_server_off_is_broken(self):
        closed = Ran("", 1, None, [], "the login closed while this command was running")

        for last_words, outcome in (("| reboot: Power down", "fail"), ("| nothing", "outage")):
            with mock.patch.object(FakeMachine, "console", lambda self: last_words), \
                    mock.patch.object(FakeMachine, "running", property(lambda self: False, lambda self, value: None), create=True):
                result = self.go(session={"mkdir": closed})
            self.assertEqual(result["outcome"], outcome)

    def test_no_login_after_the_restart_is_the_guides_fault(self):
        result = self.go(machine=["restart"])
        self.assertEqual((result["outcome"], result["failure"]["step"]), ("fail", None))
        self.assertIn("It broke at the restart.", self.printed)
        self.assertIn("| the console", self.printed)

    def test_a_guide_with_format_problems_never_starts_a_machine(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "guide.md").write_text("# Nothing\n")
            (Path(folder) / "checks.toml").write_text("")
            result = self.go(machine=["start"], guide=folder)
        self.assertIn("format", result["outage"]["problem"])

    def test_a_pass_needs_the_whole_record(self):
        folder = HERE / "guides" / "works"
        _, steps, required, checks, _ = load(folder)

        def records():
            return {
                s.name: {
                    "name": s.name, "status": "pass",
                    "commands": [{"command": c.text, "exit": 0, "problem": None} for c in s.commands],
                    "checks": [{"name": c.name, "passed": True} for c in checks if c.step == s.name],
                } for s in steps if "debian-13" in s.systems
            }

        def missing(change):
            changed = records()
            change(changed)
            return run.unproven(changed, steps, checks, required, "debian-13")

        self.assertEqual(missing(lambda r: None), [])
        self.assertTrue(missing(lambda r: r["Use them"].update(status="not run")))
        self.assertTrue(missing(lambda r: r["Use them"]["commands"].clear()))
        self.assertTrue(missing(lambda r: r["Use them"]["commands"][0].update(exit=1)))
        self.assertTrue(missing(lambda r: r["Turn on the firewall"]["checks"].pop()))

    def test_checks_look_at_the_exit_code_and_the_text(self):
        def outcome(code, text, shows=None):
            machine = mock.Mock()
            machine.run.return_value = SimpleNamespace(returncode=code, stdout=text, stderr="")
            return run.check_run(machine, Check("a", "b", run="x", shows=shows))[0]

        self.assertIsNone(outcome(0, "hello", "hell"))
        self.assertIsNone(outcome(0, ""))
        self.assertIn("doesn't contain", outcome(0, "bye", "hello"))
        self.assertIn("error code 1", outcome(1, "hello", "hello"))
        self.assertIn("login failed", outcome(255, ""))

    def test_the_summary_only_says_pass_when_both_checks_agree(self):
        result = self.go()
        for verdict in ("failure", "cancelled", None):
            result["second_check"] = verdict
            self.assertFalse(run.passed(result))
            self.assertNotIn("PASS", run.summary(result))
        result["second_check"] = "success"
        self.assertTrue(run.passed(result))
        self.assertIn("## PASS", run.summary(result))
        self.assertNotIn("second try", run.summary(result))
        failed = self.go(session={"apt install": Ran("```\nE: broken", 1, 100, [], "it ended with error code 100")})
        failed["second_check"] = "success"
        self.assertIn("## FAIL", run.summary(failed))
        self.assertIn("````text\n```\nE: broken\n````", run.summary(failed))


class VisitTests(unittest.TestCase):
    """These use a small web server on this computer."""

    def visit(self, answer, shows="hello", inside="no answer", login=0):
        import socket
        import threading

        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def serve():
            c = server.accept()[0]
            self.asked = c.recv(1000).decode()
            c.sendall(answer)
            c.close()

        threading.Thread(target=serve, daemon=True).start()
        asked = SimpleNamespace(returncode=login, stdout=inside)
        machine = SimpleNamespace(outside={80: server.getsockname()[1]}, run=lambda command, timeout: asked)
        return run.check_visit(machine, Check("a", "b", visit="http://server/", shows=shows))[0]

    def test_visits(self):
        ok = b"HTTP/1.0 200 OK\r\n\r\n<h1>hello</h1>"
        self.assertIsNone(self.visit(ok))
        self.assertIn("Host: 10.0.2.15\r\n", self.asked)
        self.assertIn("doesn't contain", self.visit(ok, shows="bye"))
        self.assertIn("404", self.visit(b"HTTP/1.0 404 Not Found\r\n\r\nhello"))
        self.assertIn("didn't load", self.visit(b""))

    def test_a_page_that_doesnt_load_is_tried_on_the_server_too(self):
        self.assertIn("The server itself can open it", self.visit(b"", inside="answered 200\n"))
        self.assertIn("The server itself can't open it either", self.visit(b""))
        self.assertIn("The server itself gets 502, not a page", self.visit(b"", inside="answered 502\n"))
        for code in (127, 255):  # Nobody could ask
            self.assertNotIn("itself", self.visit(b"", login=code))


if __name__ == "__main__":
    unittest.main()
