"""Test a guide on a blank machine.

    python3 runner/run.py test debian-13 guides/caddy results
    python3 runner/run.py record results success

`test` starts a blank machine, follows the guide in one login, checks each
result and deletes the machine. It writes `result.json` and `log.txt`.

`record` adds the verdict of the separate leftovers check and writes a summary
for GitHub's page about the run.
A run without that verdict never counts as a pass.

If a guide breaks and it looks like a network failure, `test` starts over once,
on a new blank machine. Every run ends in one of three ways:

    pass     every step and every check worked
    fail     the guide broke, and `failure` says where
    outage   something else broke, such as a download server, the test machine or
             the runner itself. `outage` says what. It says nothing about the guide
"""

import hashlib
import http.client
import json
import os
import re
import secrets
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from guide import TITLES, load
from machine import ADDRESS, SYSTEMS, Machine, MachineError, fetch_image, harmless, leftovers, scrub
from network import PROBE, judge, signs
from session import LIMIT, Session, SessionError

WHOLE_RUN = 45 * 60  # Seconds for every step together
STOPPED = "someone or something stopped the run"
OUTSIDE_WAIT = 5  # Seconds to wait for an answer from a port that should be blocked


class Broken(Exception):
    """The guide broke. `step` is None if it happened during the restart.

    `check` is what `do_check` saved about the check that failed, and `command` the guide's command that failed.
    """

    def __init__(self, step, message, output="", check=None, command=None):
        super().__init__(message)
        self.step, self.message, self.output, self.check, self.command = step, message, output, check, command


class NoListener(MachineError):
    """No program could be started on a port. That works on a blank machine, so after a guide it's the guide's doing."""


# --- The log ----------------------------------------------------------------


class Log:
    """Prints what happens and saves it to a file, with private details hidden."""

    def __init__(self, path):
        self.file = open(path, "w", encoding="utf-8")

    def say(self, text=""):
        text = harmless(scrub(text))
        print(text, flush=True)
        self.file.write(text + "\n")
        self.file.flush()

    def show(self, output):
        for line in output.splitlines():
            self.say("  | " + line)

    def close(self):
        self.file.close()


def scrubbed(value):
    """A copy of a result with private details hidden in every piece of text."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        return {scrub(key): scrubbed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [scrubbed(item) for item in value]
    return value


# --- Checks -----------------------------------------------------------------

# Sends a word to anyone who connects. It ends when its login does. It uses the server's outside
# address, so it can run next to a database that only listens on 127.0.0.1.
LISTENER = """
import socket, sys, threading
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("{address}", {port}))
s.listen()
def serve():
    while True:
        try:
            c = s.accept()[0]
            c.sendall(b"{word}")
            c.close()
        except OSError:
            pass
threading.Thread(target=serve, daemon=True).start()
print("ready", flush=True)
sys.stdin.read()
"""

CALLER = """
import socket
s = socket.create_connection(("{address}", {port}), 5)
s.settimeout(5)
print(s.recv(100).decode())
"""


class Listener:
    """A small program on one of the server's ports, for as long as the `with` block lasts."""

    def __init__(self, machine, port):
        self.machine, self.port = machine, port
        self.word = secrets.token_hex(8)

    def __enter__(self):
        sudo = "sudo " if self.port < 1024 else ""  # Only root can use the low ports
        code = LISTENER.format(address=ADDRESS, port=self.port, word=self.word)
        self.process = subprocess.Popen(
            [*self.machine.login(), f"{sudo}python3 -c {shlex.quote(code)}"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
        )
        said = b""
        if select.select([self.process.stdout], [], [], 30)[0]:
            said = self.process.stdout.readline()
            if said == b"ready\n":
                return self
        try:
            said += self.process.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:
            self.process.kill()
            said += self.process.communicate()[0]
        said = scrub(said.decode(errors="replace").strip())[-300:]
        if self.process.returncode == 255:  # SSH's own code
            raise NoListener(f"the login failed: {said}")
        raise NoListener(f"can't start a program on port {self.port} to test it with: {said}")

    def __exit__(self, *_):
        try:
            self.process.communicate(timeout=10)  # Closes its input, which ends it
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.communicate()

    def answers_inside(self):
        """Whether the server itself can reach the program."""
        try:
            done = self.machine.run(f"python3 -c {shlex.quote(CALLER.format(address=ADDRESS, port=self.port))}", timeout=30)
        except subprocess.TimeoutExpired:
            return False
        return done.returncode == 0 and done.stdout.strip() == self.word


def from_outside(machine, port, wait=OUTSIDE_WAIT):
    """Connect to a port from outside the server. Returns what came back.

    QEMU accepts the connection even when nothing answers inside, so only data
    that arrives counts as reaching the server.
    """
    import socket

    got, end = b"", time.monotonic() + wait
    try:
        with socket.create_connection(("127.0.0.1", machine.outside[port]), wait) as s:
            while (left := end - time.monotonic()) > 0 and len(got) < 1000:
                s.settimeout(left)
                data = s.recv(1000)
                if not data:
                    break
                got += data
    except ConnectionRefusedError as e:
        raise MachineError(f"QEMU isn't passing on port {port}") from e
    except OSError:
        pass  # It timed out or was cut off, so nothing more is coming
    return got


def prove_reachable(machine, port):
    """Make sure a port can be reached before the guide starts.

    Otherwise a fault in the test setup would look just like a firewall.
    """
    with Listener(machine, port) as listener:
        if from_outside(machine, port) != listener.word.encode():
            raise MachineError(f"port {port} can't be reached on a blank machine, so there's no way to test that a guide blocks it")


def check_run(machine, check):
    """Returns what went wrong, or None, and the output."""
    try:
        done = machine.run(check.run, timeout=60)
    except subprocess.TimeoutExpired:
        return "it didn't finish within 60 seconds", ""
    output = done.stdout + done.stderr
    if done.returncode == 255:
        return "the login failed, or the command ended with error code 255", output
    if done.returncode:
        return f"it ended with error code {done.returncode}", output
    if check.shows and check.shows not in output:
        return f"the output doesn't contain {check.shows!r}", output
    return None, output


def opens_inside(machine, url):
    """Whether the server itself can open a page, in words. A page that only fails from outside points to a firewall."""
    try:
        done = machine.run(f"python3 -c {shlex.quote(PROBE)} {shlex.quote(url)}", timeout=30)
    except subprocess.TimeoutExpired:
        return ""
    if done.returncode:  # The login failed, or there's no Python. Either way, nobody could try
        return ""
    answer = re.match(r"answered (\d+)", done.stdout)
    if not answer:
        return ". The server itself can't open it either"
    return ". The server itself can open it" if answer[1] == "200" else f". The server itself gets {answer[1]}, not a page"


def check_visit(machine, check):
    url = urlsplit(check.visit)
    port = url.port or 80
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    # A reader's browser asks for the server by its address, so this does too
    host = ADDRESS if port == 80 else f"{ADDRESS}:{port}"
    connection = http.client.HTTPConnection("127.0.0.1", machine.outside[port], timeout=10)
    try:
        connection.request("GET", path, headers={"Host": host})
        answer = connection.getresponse()
        body = answer.read(1 << 20).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException) as e:
        if isinstance(e, TimeoutError):
            why = "nothing came back within 10 seconds"
        elif isinstance(e, ConnectionError):  # QEMU connects first, and then finds that nothing answers inside
            why = "nothing answered"
        else:
            why = "the answer didn't make sense"
        inside = opens_inside(machine, f"http://{host}{path}")
        return f"the page at {check.visit} didn't load from outside: {why}{inside}", f"{type(e).__name__}: {e}"
    finally:
        connection.close()
    if answer.status != 200:
        return f"visiting {check.visit} from outside gave {answer.status} {answer.reason}, not a page", body
    if check.shows not in body:
        return f"the page at {check.visit} doesn't contain {check.shows!r}", body
    return None, body


def check_blocked_port(machine, check):
    port = check.blocked_port
    try:
        with Listener(machine, port) as listener:
            if not listener.answers_inside():
                return f"a program on port {port} doesn't answer on the server itself", ""
            got = from_outside(machine, port)
            if not got and not listener.answers_inside():
                return f"a program on port {port} stopped answering during the check", ""
    except NoListener as e:
        return str(e), ""
    if got:
        return f"port {port} can be reached from outside", ""
    return None, "It answers on the server itself, and nothing comes back from outside"


def do_check(machine, check):
    """Do one check. Returns what to save about it."""
    began = time.monotonic()
    if check.run is not None:
        problem, output = check_run(machine, check)
    elif check.visit is not None:
        problem, output = check_visit(machine, check)
    else:
        problem, output = check_blocked_port(machine, check)
    return {
        "name": check.name, "command": check.run, "after_restart": check.after_restart, "passed": problem is None,
        "problem": problem, "output": output, "seconds": round(time.monotonic() - began, 1),
    }


# --- Following a guide ------------------------------------------------------


def ports_to_forward(checks):
    ports = {c.blocked_port for c in checks if c.blocked_port}
    return ports | {urlsplit(c.visit).port or 80 for c in checks if c.visit}


def run_checks(machine, checks, step, record, log):
    """Do some of a step's checks. The first one that fails breaks the guide."""
    failed = None
    for check in checks:
        done = do_check(machine, check)
        record["checks"].append(done)
        log.say(f"  {'PASS' if done['passed'] else 'FAIL'}  {check.name}")
        if not done["passed"]:
            if done["command"]:
                log.say(f"        It ran: {done['command']}")
            log.say(f"        {done['problem']}")
            log.show(done["output"])
            failed = failed or done
    if failed:
        record["status"] = "fail"
        raise Broken(step.name, failed["problem"], failed["output"], check=failed)


def follow(machine, steps, checks, system, records, log):
    """Follow the steps in one login, then restart if a check needs it. Raises Broken if the guide breaks."""
    end = time.monotonic() + WHOLE_RUN
    steps = [step for step in steps if system in step.systems]
    try:
        with Session(machine.login("-tt", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4")) as session:
            for step in steps:
                record = records[step.name]
                log.say(f"\nStep: {step.name}")
                for command in step.commands:
                    log.say("  $ " + command.text.replace("\n", "\n    "))
                    ran = session.run(command.text, command.prompts, limit=min(LIMIT, end - time.monotonic()))
                    record["commands"].append({
                        "command": command.text, "line": command.line, "exit": ran.exit, "seconds": ran.seconds,
                        "answers": ran.answers, "output": ran.output, "problem": ran.problem,
                        "stuck": ran.stuck,
                    })
                    log.show(ran.output)
                    if time.monotonic() >= end:  # Slowness all along, so this command isn't to blame
                        raise MachineError(f"the whole run took over {WHOLE_RUN // 60} minutes")
                    for answer in ran.answers:
                        log.say(f"  Answered {answer['question']!r} with {answer['answer'] or 'Enter'!r}")
                    if ran.problem:
                        log.say(f"  FAIL  {ran.problem}")
                        record["status"] = "fail"
                        raise Broken(step.name, ran.problem, ran.output, command=command)
                    log.say(f"  Done in {ran.seconds} s")
                run_checks(machine, [c for c in checks if c.step == step.name and not c.after_restart], step, record, log)
                record["status"] = "pass"
    except SessionError as e:
        raise MachineError(str(e)) from e

    later = [(step, [c for c in checks if c.step == step.name and c.after_restart]) for step in steps]
    if any(those for _, those in later):
        log.say("\nRestarting the server")
        try:
            machine.restart()
        except MachineError as e:
            if not machine.running:
                raise
            console = machine.console()
            log.show(console)
            raise Broken(None, f"after the restart, {e}", console) from e
        log.say(f"  Back up. Services: {machine.wait_for_services()}")
        for step, those in later:
            run_checks(machine, those, step, records[step.name], log)


def unproven(records, steps, checks, required, system):
    """Go through the record of a run and look for anything that didn't happen. A pass needs an empty list."""
    missing = []
    for step in steps:
        if system not in step.systems:
            continue
        record = records[step.name]
        if record["status"] != "pass" or [c["command"] for c in record["commands"]] != [c.text for c in step.commands]:
            missing.append(f'the step "{step.name}" didn\'t finish')
        missing += [f'a command in "{step.name}" failed' for c in record["commands"] if c["exit"] != 0 or c["problem"]]
        passed = [c["name"] for c in record["checks"] if c["passed"]]
        missing += [f'the check "{c.name}" didn\'t pass' for c in checks if c.step == step.name and c.name not in passed]
    for name in required[system]:
        if name not in records or records[name]["status"] != "pass":
            missing.append(f'the required step "{name}" didn\'t run')
    return missing


def fingerprint(folder):
    """Which version of the guide this is."""
    version = {name: hashlib.sha256((Path(folder) / name).read_bytes()).hexdigest() for name in ("guide.md", "checks.toml")}
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True, text=True)
    return version | {"commit": done.stdout.strip() or None}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def network_signs(records, checks):
    """Everything in the record of a run that points to the network.

    It covers commands that worked too, but only for what apt says it missed.
    `apt update` can report success without a source, and then a later step breaks.
    """
    commands = {c.name: c.run for c in checks if c.run}
    found = []
    for step in records.values():
        said = [(c["command"], c["output"], c["stuck"], not c["problem"]) for c in step["commands"]]
        said += [(commands[c["name"]], c["output"], False, c["passed"]) for c in step["checks"] if c["name"] in commands]
        for command, output, stuck, worked in said:
            for sign in signs(command, output, stuck, worked):
                sign.step = step["name"]
                found.append(sign)
    return found


def service_logs(machine, output, failed_before):
    """What the services behind a failure wrote to the server's own log.

    When a service rejects its settings, the terminal only says that it failed. The reason is in that log.
    """
    try:
        names = re.findall(r"^Job for (\S+) (?:failed|canceled)", output, re.M)
        names = names or [name for name in machine.failed_services() if name not in failed_before]
        found = {name: machine.service_log(name) for name in dict.fromkeys(names[:3])}
    except (OSError, subprocess.SubprocessError):  # The guide can break the login as well
        return {}
    return {name: text for name, text in found.items() if text}


def report_on(broken, records, logs):
    """Everything there is to say about where and how a guide broke."""
    check, command = broken.check or {}, broken.command
    checks = records[broken.step]["checks"] if broken.step else []
    return {
        "step": broken.step, "check": check.get("name"), "after_restart": check.get("after_restart", broken.step is None),
        "command": command.text if command else check.get("command"), "line": command.line if command else None,
        "problem": broken.message, "output": broken.output, "service_logs": logs,
        "also_failed": [
            {"check": c["name"], "problem": c["problem"]} for c in checks if not c["passed"] and c["name"] != check.get("name")
        ],
        "steps_not_run": sum(r["status"] == "not run" for r in records.values()),
    }


def outage(kind, problem, step=None, output=""):
    """`kind` is download, machine, runner or stopped."""
    return {"kind": kind, "problem": problem, "step": step, "output": output}


def attempt(system, steps, required, checks, image, log):
    """Follow the guide once, on a blank machine of its own. Always returns what happened, whatever goes wrong."""
    tried = {"outcome": "outage", "failure": None, "outage": None, "network": [], "steps": []}
    records, machine, logs = {}, None, {}
    for step in steps:
        status = "not run" if system in step.systems else "other system"
        records[step.name] = {"name": step.name, "status": status, "commands": [], "checks": []}
    tried["steps"] = list(records.values())
    try:
        machine = Machine(image, ports=ports_to_forward(checks))
        with machine:
            try:
                machine.wait_for_login()
                machine.wait_for_setup()
                log.say(f"The machine is up. Services: {machine.wait_for_services()}")
                found = machine.run('. /etc/os-release; echo "$ID $VERSION_ID"').stdout.strip()
                if found != " ".join(SYSTEMS[system]["os"]):
                    raise MachineError(f"wrong system: {found}")
                machine.hold_updates()
                for port in sorted({c.blocked_port for c in checks if c.blocked_port}):
                    prove_reachable(machine, port)
                failed_before = machine.failed_services()
                follow(machine, steps, checks, system, records, log)
            except Broken as e:
                if not machine.running:
                    if "reboot: Power down" in machine.console():  # Linux's last words after `poweroff`
                        e.message = "the guide switched the server off"
                        raise
                    raise MachineError("the machine stopped by itself") from e
                # These need the machine, so they can't wait until it's gone
                logs = service_logs(machine, e.output, failed_before)
                for name, text in logs.items():
                    log.say(f"\nThe server's own log about {name}:")
                    log.show(text)
                tried["network"] = judge(network_signs(records, checks), machine)
                raise
            except Exception:
                log.say(machine.console())
                raise
        if missing := unproven(records, steps, checks, required, system):
            raise RuntimeError("the run looked fine, but its record doesn't show it: " + "; ".join(missing))
        tried["outcome"] = "pass"
    except Broken as e:
        down = next((sign for sign in tried["network"] if sign["outage"]), None)
        if down:
            tried["outage"] = outage("download", down["said"], down["step"], e.output)
        else:
            tried["outcome"], tried["failure"] = "fail", report_on(e, records, logs)
    except (MachineError, OSError, subprocess.SubprocessError) as e:
        tried["outage"] = outage("machine", f"{type(e).__name__}: {e}")
    except (KeyboardInterrupt, SystemExit):
        tried["outage"] = outage("stopped", STOPPED)
    except Exception as e:  # A fault in the runner itself
        log.show(traceback.format_exc())
        tried["outage"] = outage("runner", f"the runner crashed: {type(e).__name__}: {e}")

    left = leftovers()
    if left or (machine and not machine.gone):
        tried["outcome"], tried["failure"] = "outage", None
        tried["outage"] = outage("machine", "something was left behind: " + ("; ".join(left) or "the machine"))
    return tried


def explain(failure):
    """The failure report, as pairs of a sentence and the text to show under it. The log and the summary both use it."""
    where = f"It broke at the step \"{failure['step']}\"" if failure["step"] else "It broke at the restart"
    if failure["line"]:
        where += f", at the command on line {failure['line']} of guide.md"
    if failure["check"]:
        where += f", at the check \"{failure['check']}\"" + (" after the restart" if failure["after_restart"] else "")
    problem, left = failure["problem"], failure["steps_not_run"]
    said = [
        (where + ".", f"$ {failure['command']}" if failure["command"] else ""),
        (problem[:1].upper() + problem[1:] + ".", failure["output"]),
    ]
    said += [(f"The server's own log about {name}:", text) for name, text in failure["service_logs"].items()]
    said += [(f"The check \"{other['check']}\" failed too: {other['problem']}.", "") for other in failure["also_failed"]]
    if left:
        said.append((f"{left} step{'s' if left > 1 else ''} after it didn't run.", ""))
    return [(sentence, excerpt(text)) for sentence, text in said]


def excerpt(text, first=5, last=30):
    """The start and the end of a long text. What went wrong is mostly near the end, and a page's title at the start."""
    # Half an address wouldn't look like one anymore, so they're hidden before the cut
    lines = [line if len(line) <= 500 else line[:500] + " [...]" for line in scrub(text).splitlines()]
    if len(lines) > first + last:
        lines[first:-last] = [f"[{len(lines) - first - last} lines left out here. They're in log.txt]"]
    return "\n".join(lines)


def say_what_happened(tried, log):
    log.say(f"\nResult: {tried['outcome'].upper()}")
    if tried["failure"]:
        for sentence, text in explain(tried["failure"]):
            log.say("  " + sentence)
            log.show(text)
    if tried["outage"]:
        log.say(f"  Kind: {tried['outage']['kind']}")
        log.say(f"  {tried['outage']['problem']}")
    for sign in tried["network"]:
        log.say(f"  Network: {sign['said']}")
        for t in sign["tried"]:
            log.say(f"    {t['url']} from outside: {t['outside']}" + (f". From the test machine: {t['inside']}" if t["inside"] else ""))


def fetch(system, folder, log):
    """Download the system's image. If that fails, try it once more."""
    try:
        return fetch_image(system, folder)
    except MachineError as e:
        log.say(f"{e}. Trying the image once more")
        return fetch_image(system, folder)


def test(system, folder, log, image=None):
    """Test one guide on one system. Always returns a result, whatever goes wrong."""
    result = {
        "guide": Path(folder).name, "title": None, "system": system, "outcome": "outage", "failure": None, "outage": None,
        "network": [], "steps": [], "first_try": None, "started": now(), "finished": None, "version": None, "image": None,
        "second_check": None,
    }
    kind = "runner"  # What to call it if something goes wrong outside a try
    try:
        result["version"] = fingerprint(folder)
        title, steps, required, checks, problems = load(folder)
        if problems:
            raise MachineError("the guide's format is wrong: " + "; ".join(problems))
        result["title"] = title
        log.say(f"{title}, on a blank {TITLES[system]} machine")
        with tempfile.TemporaryDirectory(prefix="images-") as images:
            kind = "download"
            path, checksum = image or fetch(system, images, log)
            kind = "runner"
            result["image"] = {"name": SYSTEMS[system]["image"], "checksum": checksum}
            tried = attempt(system, steps, required, checks, path, log)
            say_what_happened(tried, log)
            if tried["network"] and tried["outcome"] != "pass" and (tried["failure"] or tried["outage"]["kind"] == "download"):
                log.say("\nThat looks like a network failure, so start over once on a new blank machine\n")
                result["first_try"] = tried
                tried = attempt(system, steps, required, checks, path, log)
                say_what_happened(tried, log)
        result.update(tried)
    except (KeyboardInterrupt, SystemExit):
        result["outcome"], result["outage"] = "outage", outage("stopped", STOPPED)
    except Exception as e:
        if not isinstance(e, MachineError):
            kind = "runner"
            log.show(traceback.format_exc())
        result["outcome"], result["outage"] = "outage", outage(kind, f"{type(e).__name__}: {e}")
    if result["outage"] and not result["steps"]:  # It never got as far as a try
        log.say(f"\nResult: OUTAGE\n  {result['outage']['problem']}")
    result["finished"] = now()
    return scrubbed(result)


# --- The summary ------------------------------------------------------------


def passed(result):
    return result["outcome"] == "pass" and result["second_check"] == "success"


def fenced(text):
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def literal(text):
    """Text that looks the same on the page, whatever Markdown or HTML is in it."""
    return re.sub(r"([!-/:-@\[-`{-~])", r"\\\1", text)


def summary(result):
    """The result as Markdown, for GitHub's page about the run."""
    if passed(result):
        verdict = "PASS"
    elif result["outcome"] == "fail":
        verdict = "FAIL"
    elif result["outcome"] == "pass":
        verdict = "NO RESULT"  # The leftovers check didn't agree
    else:
        verdict = "OUTAGE"
    lines = [f"## {verdict}: {result['title'] or result['guide']} on {TITLES[result['system']]}", ""]
    if result["failure"]:
        for sentence, text in explain(result["failure"]):
            lines += [literal(sentence), "", *([fenced(text), ""] if text else [])]
    lines += ["| Step | Result | Commands | Checks passed |", "|---|---|---|---|"]
    for step in result["steps"]:
        good = sum(c["passed"] for c in step["checks"])
        name = step["name"].replace("|", "\\|")
        lines.append(f"| {name} | {step['status']} | {len(step['commands'])} | {good} of {len(step['checks'])} |")
    if out := result["outage"]:
        what = {
            "download": "A download server couldn't be reached", "machine": "The test machine broke",
            "runner": "The runner broke", "stopped": "The run was stopped",
        }[out["kind"]]
        where = f' at the step "{out["step"]}"' if out["step"] else ""
        lines += ["", f"{what}{where}. That says nothing about the guide.", "", fenced(out["problem"])]
    if first := result["first_try"]:
        said = next(sign["said"] for sign in first["network"])
        lines += ["", "This was the second try, on a new blank machine. The first one looked like a network failure:", "", fenced(said)]
    if result["second_check"] != "success":
        lines += ["", f"The separate leftovers check said: {result['second_check']}"]
    if result["image"]:
        lines += ["", f"Image: `{result['image']['name']}`, checksum `{result['image']['checksum'][:16]}`"]
    if result["version"]:
        lines += ["", f"Guide: commit `{(result['version']['commit'] or 'unknown')[:7]}`"]
    return "\n".join(lines)


def main(args):
    if len(args) == 4 and args[0] == "test" and args[1] in SYSTEMS:
        # A cancelled job gets SIGTERM. Turn it into an exit, so the machine is still deleted.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        out = Path(args[3])
        out.mkdir(parents=True, exist_ok=True)
        log = Log(out / "log.txt")
        result = test(args[1], args[2], log)
        log.close()
        (out / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return {"pass": 0, "fail": 1}.get(result["outcome"], 2)
    if len(args) == 3 and args[0] == "record":
        path = Path(args[1]) / "result.json"
        if not path.exists():
            print("NO RESULT: the run never saved one")
            return 1
        result = json.loads(path.read_text(encoding="utf-8"))
        result["second_check"] = args[2]
        path.write_text(json.dumps(result, indent=2), encoding="utf-8")
        if page := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(page, "a", encoding="utf-8") as f:
                f.write(summary(result) + "\n")
        print("PASS" if passed(result) else "This run doesn't count as a pass")
        return 0 if passed(result) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
