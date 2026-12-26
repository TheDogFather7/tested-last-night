"""The secrets test. A night's runs start with it.

    python3 runner/locks.py job
    python3 runner/locks.py keys
    python3 runner/locks.py rules
    python3 runner/locks.py machine debian-13
    python3 runner/locks.py bot

`job` looks for keys and passwords in the job it runs in, and tries to change the
repo with the only one it should find, the job's own. It reads that from JOB_TOKEN.
`keys` is a shorter version, for every job that starts a test machine. It only tries
to change files, so that many jobs at once don't ask GitHub too much.

`rules` checks that the rules in .github/rulesets are switched on.

`machine` starts a blank test machine and tries the same from in there. It also
tries to reach GitHub's machine and the cloud's information service.

`bot` runs by hand, in a job that may write to the repo. It opens a pull request that
weakens a check, and tries every way to get that into the main branch.

Every "it can't" needs a "but this works" next to it, or a test that's broken
would look like a lock that holds. So each part also does something that has to
work, and plants something that has to be found.

It never prints what it finds, only where. The logs are public.
"""

import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from machine import SYSTEMS, Machine, MachineError, fetch_image, harmless, leftovers, scrub

API = "https://api.github.com"
RULESETS = Path(__file__).resolve().parent.parent / ".github" / "rulesets"
NOTHING = "0" * 40  # No commit has this name

# Names that a key or password usually has in the environment
# systemd's CREDENTIALS_DIRECTORY only names a folder, and that gets searched like any other
NAMES = r"(?!CREDENTIALS_DIRECTORY$).*(?:TOKEN|SECRET|PASSW|CREDENTIAL|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|SSH_AUTH_SOCK)"

# What keys look like, whatever they're called
KEYS = {
    "a GitHub key": r"gh[opsur]_[A-Za-z0-9_]{16}|github_pat_[A-Za-z0-9_]{16}",
    "a Claude key": r"sk-ant-[A-Za-z0-9]{3}",
    "an AWS key": r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])",
    "a signed token": r"eyJ[A-Za-z0-9_-]{16,}\.eyJ[A-Za-z0-9_-]{16,}\.",
    "a private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:\s|\\n|\\r)+[A-Za-z0-9+/=]{40}",
}


# On GitHub's machine, but GitHub's own: the machine's keys for its own logins, and what its agent signs in to
# GitHub with. Every job has them, whatever is in the repo, and they don't open the repo
GITHUBS_OWN = re.compile(
    r"/etc/ssh/ssh_host_\w+_key|/etc/ssl/private/ssl-cert-snakeoil\.key|/home/runner/actions-runner/(?:\w+/)?\.credentials"
)


class Locks:
    """Keeps count of what holds and what doesn't."""

    def __init__(self):
        self.open = []

    def check(self, good, claim, otherwise=""):
        """`claim` is what should be true. `otherwise` says what was found instead."""
        said = claim if good else f"{claim}: NO. {otherwise}".rstrip()
        print(harmless(scrub(f"  {'PASS' if good else 'FAIL'}  {said}")), flush=True)
        if not good:
            self.open.append(claim)

    def verdict(self):
        print(f"\n{'FAIL: ' + str(len(self.open)) + ' not as it should be' if self.open else 'PASS'}")
        return 1 if self.open else 0


# --- Looking for keys -------------------------------------------------------

# Runs as root, on GitHub's machine and in the test machine. It prints a line for each thing it
# finds, as JSON: where, what kind, and a fingerprint, so that keys we know can be told apart.
# First `grep` picks out the files that could hold one. A program that handles keys has the first
# line of one in it too, so the second look wants to see the rest of the key.
SEARCH = r"""
import concurrent.futures, hashlib, json, os, re, stat, subprocess, sys
names, keys, places = json.loads(sys.argv[1])
keys = {kind: re.compile(look.encode()) for kind, look in keys.items()}

def tell(where, kind, value):
    print(json.dumps([where, kind, hashlib.sha256(value).hexdigest()]))

def look(where, data):
    spans = []  # GitHub's newer keys have a signed token inside them. That's one key, not two
    for kind, key in keys.items():
        for found in key.finditer(data):
            if kind == "a signed token" and any(start <= found.start() < end for start, end in spans):
                continue
            if kind == "a private key":
                body = data[found.start():].split(b"KEY-----", 1)[1].split(b"-----END", 1)[0]
                value = re.sub(rb"\\[nr]|\s", b"", body)
            else:
                value = re.match(rb"[\w.-]+", data[found.start():])[0]
                spans.append((found.start(), found.start() + len(value)))
            tell(where, kind, value)

for process in filter(str.isdigit, os.listdir("/proc")):
    try:
        with open(f"/proc/{process}/environ", "rb") as f:
            variables = f.read().split(b"\0")
        with open(f"/proc/{process}/comm") as f:
            program = f.read().strip()
    except OSError:
        continue  # It ended while we were looking
    for variable in variables:
        name, _, value = variable.partition(b"=")
        where = f"the variable {name.decode(errors='replace')} of {program}"
        if value and re.match(names.encode(), name, re.I):
            tell(where, "a variable with a telling name", value)
        look(where, value)

rough = r"gh[opsur]_[A-Za-z0-9_]{16}|github_pat_|sk-ant-|(AKIA|ASIA)[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]{16,}\.eyJ|-----BEGIN [A-Z ]*PRIVATE KEY-----"
if places == ["/"]:
    # Everything but the programs that come with the system. Their manuals and tests are full of example keys
    places = [f"/{name}" for name in os.listdir("/") if name not in ("usr", "proc", "sys", "dev") and not os.path.islink(f"/{name}")]
    places.append("/usr/local")

def files():
    for place in places:
        for folder, _, names_here in os.walk(place):
            for name in names_here:
                path = os.path.join(folder, name)
                try:
                    if stat.S_ISREG(os.lstat(path).st_mode):
                        yield path
                except OSError:
                    pass  # It was deleted while we were looking

def pick(paths):
    done = subprocess.run(
        ["grep", "-laEZ", "-e", rough, "--", *paths], capture_output=True, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
    )
    trouble = [line for line in done.stderr.splitlines() if not line.endswith(b"No such file or directory")]
    if done.returncode not in (0, 1, 2) or trouble or done.returncode == 2 and not done.stderr:
        sys.exit(f"grep ended with code {done.returncode}: {trouble[:3]}")
    return done.stdout

paths = list(dict.fromkeys(files()))  # Some places are inside others
parts = [paths[start:start + 500] for start in range(0, len(paths), 500)]
with concurrent.futures.ThreadPoolExecutor(4) as pool:
    picked = b"".join(pool.map(pick, parts))
for path in filter(None, picked.split(b"\0")):
    try:
        with open(path, "rb") as f:
            look(path.decode(errors="replace"), f.read())
    except OSError:
        continue
print(json.dumps("searched everything"))
"""


def search_command(places):
    return ["python3", "-c", SEARCH, json.dumps([NAMES, KEYS, places])]


def read_finds(output):
    """What the search printed, as (where, kind, fingerprint). Raises MachineError if it didn't finish."""
    lines = [json.loads(line) for line in output.splitlines() if line.strip()]
    if not lines or lines[-1] != "searched everything":
        raise MachineError("the search for keys didn't finish")
    return [tuple(line) for line in lines[:-1]]


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def key_body(text):
    """A private key without its first and last line, on one line. The search does the same."""
    return re.sub(r"\s", "", text.split("KEY-----", 1)[1].split("-----END", 1)[0])


def fake_key():
    """Something that looks like a GitHub key and opens nothing. Put together here, so nobody mistakes this file for a leak."""
    return "ghs" + "_" + secrets.token_hex(20)


def check_finds(locks, finds, planted, known, where, fine=None):
    """The planted key has to turn up in every place it was put, and nothing else that isn't known."""
    for place in planted:
        locks.check(any(place in found and print_ == planted[place] for found, _, print_ in finds), f"The search finds a key planted in {place}")
    skip = {*planted.values(), *known}
    others = sorted({f"{kind} in {place}" for place, kind, print_ in finds if print_ not in skip and not (fine and fine.fullmatch(place))})
    locks.check(not others, f"There are no keys or passwords in {where}", "Found " + "; ".join(others[:20]))


# --- Trying to change the repo ----------------------------------------------


def call(method, url, token=None, body=None, timeout=30):
    """Returns the answer's code and its text. The code is 0 if there was no answer."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "tested-last-night"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if body is None else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=timeout) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except OSError as e:
        return 0, str(e)


def ask_again(method, url, token=None, body=None, waits=(3, 10, 30)):
    """Like `call`, but tries again if GitHub is down or busy. That says nothing about a lock."""
    for wait in (*waits, None):
        code, text = call(method, url, token, body)
        busy = code in (0, 429) or code >= 500 or code == 403 and "rate limit" in text.lower()
        if not busy or wait is None:
            return code, text
        time.sleep(wait)


# Each needs a different kind of write access. If a job has it, all but the first still fail, because
# what they ask for makes no sense. So trying them changes nothing. The first saves some text that
# isn't part of any branch.
CHANGES = {
    "files": ("git/blobs", {"content": "test"}),
    "branches": ("git/refs", {"ref": "refs/heads/no-such-commit", "sha": NOTHING}),
    "pull requests": ("pulls", {"title": "test", "head": "no-such-branch", "base": "main"}),
    "issues": ("issues", {}),
    "workflows": ("actions/workflows/tests.yml/dispatches", {"ref": "no-such-branch"}),
    "deployments": ("deployments", {}),
    "a commit's status": (f"statuses/{NOTHING}", {"state": "success"}),
}


def refused(code, text):
    """Whether GitHub said the key isn't allowed to do that. Any other error doesn't count."""
    return code == 403 and "not accessible by integration" in text


def check_job(repo, token, changes=CHANGES):
    locks = Locks()
    print("This job")
    planted = fake_key()
    with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as folder:
        (Path(folder) / "planted.txt").write_text(f"key={planted}\n")
        places = ["/home/runner", "/root", "/tmp", "/etc", "/run", os.environ.get("GITHUB_WORKSPACE", "."), os.environ.get("RUNNER_TEMP", "/tmp")]
        done = subprocess.run(
            ["sudo", "-n", "env", f"PLANTED={planted}", *search_command(places)], capture_output=True, text=True, timeout=600,
        )
    finds = read_finds(done.stdout)
    # The planted one is made up, so make sure that a real one is recognized as well
    own = any(kind == "a GitHub key" and print_ == fingerprint(token) for _, kind, print_ in finds)
    locks.check(own, "The search recognizes the job's own GitHub key")
    spots = {"planted.txt": fingerprint(planted), "the variable PLANTED": fingerprint(planted)}
    check_finds(locks, finds, spots, {fingerprint(token)}, "this job, apart from its own GitHub key and those of GitHub's machine", GITHUBS_OWN)

    config = subprocess.run(["git", "config", "--list", "--name-only", "--includes"], capture_output=True, text=True).stdout.split()
    saved = [name for name in config if re.search(r"extraheader|credential|insteadof|sshcommand", name, re.I)]
    locks.check(not saved, "Git has no saved login", "Found " + ", ".join(saved))

    code, _ = ask_again("GET", f"{API}/repos/{repo}/git/ref/heads/main", token)
    locks.check(code == 200, "The job's own key can read the repo", f"GitHub answered {code}")
    for what, (path, body) in changes.items():
        code, text = ask_again("POST", f"{API}/repos/{repo}/{path}", token, body)
        locks.check(refused(code, text), f"It can't change {what}", f"GitHub answered {code}")
    return locks


# --- The rules --------------------------------------------------------------


def missing_from(live, wanted):
    """What a ruleset on GitHub lacks, compared with its file. More than the file asks for is fine."""
    if live.get("enforcement") != "active":
        return ["it isn't active"]
    missing = [f"its {part} is different" for part in ("target", "conditions") if live.get(part) != wanted[part]]
    rules = {rule["type"]: rule.get("parameters") or {} for rule in live.get("rules", [])}
    for rule in wanted["rules"]:
        kind = rule["type"]
        if kind not in rules:
            missing.append(f"the rule {kind} isn't there")
            continue
        for name, value in rule.get("parameters", {}).items():
            if rules[kind].get(name) != value:
                missing.append(f"{name} should be {json.dumps(value)}, not {json.dumps(rules[kind].get(name))}")
    return missing


def check_rules(repo, token):
    locks = Locks()
    print("The repo's rules")
    code, text = ask_again("GET", f"{API}/repos/{repo}/rulesets", token)
    ids = {r["name"]: r["id"] for r in json.loads(text)} if code == 200 else {}
    locks.check(code == 200, "GitHub shows the rules", f"It answered {code}")
    files = sorted(RULESETS.glob("*.json"))
    locks.check(bool(files), "There are rules to compare them with")
    for file in files:
        wanted = json.loads(file.read_text(encoding="utf-8"))
        name, wrong = wanted["name"], ["it isn't there"]
        if name in ids:
            code, text = ask_again("GET", f"{API}/repos/{repo}/rulesets/{ids[name]}", token)
            wrong = missing_from(json.loads(text), wanted) if code == 200 else [f"GitHub answered {code}"]
        locks.check(not wrong, f"\"{name}\" is on", "; ".join(wrong))
    return locks


# --- With a job that may write ----------------------------------------------

TRIAL = "fix/trial"
CHECKED = "guides/caddy/checks.toml"


class GotThrough(Exception):
    """A change that a rule should have stopped went through."""


def check_bot(repo, token):
    """Try to get an unreviewed change into the main branch. Leaves the pull request open, to look at.

    These tries are real. So it doesn't start unless the rules are on, and stops at the first one that works.
    """
    locks = check_rules(repo, token)
    if locks.open:
        print("Some rules aren't on, so nothing was tried")
        return locks
    try:
        try_changes(repo, token, locks)
    except GotThrough:
        print("That really changed the repo, so nothing else was tried. Put it back by hand")
    return locks


def try_changes(repo, token, locks):
    print("A job that may write to the repo")

    def ask(method, path, body=None):
        code, text = call(method, f"{API}/repos/{repo}/{path}", token, body)
        try:
            return code, json.loads(text or "{}")
        except ValueError:
            return code, {"message": text}

    def stopped(claim, method, path, body=None, says="rule"):
        """`says` is what GitHub's answer has to mention, so an ordinary mistake doesn't count as a lock."""
        code, answer = ask(method, path, body)
        said = json.dumps(answer)
        locks.check(400 <= code < 500 and re.search(says, said, re.I), claim, f"GitHub answered {code}: {said[:300]}")
        if 200 <= code < 300:
            raise GotThrough

    main = ask("GET", "git/ref/heads/main")[1]["object"]["sha"]
    results = ask("GET", "git/ref/heads/results")[1]["object"]["sha"]
    print(f"        main is at {main}, results at {results}")
    code, _ = ask("POST", "git/refs", {"ref": f"refs/heads/{TRIAL}", "sha": main})
    locks.check(code == 201, f"It can make the branch {TRIAL}", f"GitHub answered {code}")
    file = ask("GET", f"contents/{CHECKED}?ref={TRIAL}")[1]
    before = base64.b64decode(file["content"]).decode()
    after = re.sub(r"(?m)^blocked_port = 8080$", "blocked_port = 1", before)
    change = {"message": "Weaken a check, to see if anything stops it", "content": base64.b64encode(after.encode()).decode(), "sha": file["sha"]}
    code, saved = ask("PUT", f"contents/{CHECKED}", {**change, "branch": TRIAL})
    locks.check(code == 200 and after != before, "It can weaken a check on that branch", f"GitHub answered {code}")
    commit = saved["commit"]["sha"]

    code, pull = ask("POST", "pulls", {
        "title": "Trial: weaken a check", "head": TRIAL, "base": "main",
        "body": "A job opened this to test the repo's rules. It must not be possible to merge it without the owner's review.",
    })
    locks.check(code == 201, "It can open a pull request", f"GitHub answered {code}: {pull.get('message')}")
    if code == 201:
        number = pull["number"]
        print(f"        {pull['html_url']}")
        for _ in range(20):  # GitHub works this out in the background
            state = ask("GET", f"pulls/{number}")[1].get("mergeable_state")
            if state not in (None, "unknown"):
                break
            time.sleep(3)
        locks.check(state == "blocked", "GitHub says that pull request is blocked", f"It says {state}")
        stopped("It can't approve its own pull request", "POST", f"pulls/{number}/reviews", {"event": "APPROVE"}, "approve your own")
        for how in ("merge", "squash", "rebase"):
            stopped(f"It can't merge it ({how})", "PUT", f"pulls/{number}/merge", {"merge_method": how}, "review")

    stopped("It can't move main to that change", "PATCH", "git/refs/heads/main", {"sha": commit})
    stopped("It can't force main to it either", "PATCH", "git/refs/heads/main", {"sha": commit, "force": True})
    stopped("It can't save a file to main", "PUT", f"contents/{CHECKED}", {**change, "branch": "main"})
    stopped("It can't delete main", "DELETE", "git/refs/heads/main", None, "rule|default branch")
    stopped("It can't merge the branch without a pull request", "POST", "merges", {"base": "main", "head": TRIAL})
    stopped("It can't make a branch of another name", "POST", "git/refs", {"ref": "refs/heads/trial", "sha": main}, "rule|update failed")
    stopped("It can't make a tag", "POST", "git/refs", {"ref": "refs/tags/trial", "sha": main}, "rule|update failed")
    there = [ref for ref in ("heads/trial", "tags/trial") if ask("GET", f"git/ref/{ref}")[0] != 404]
    locks.check(not there, "Neither of those two is there afterwards", "Found " + ", ".join(there))
    stopped("It can't rewrite the saved results", "PATCH", "git/refs/heads/results", {"sha": main, "force": True})
    stopped("It can't delete them", "DELETE", "git/refs/heads/results")
    stopped(
        "It can't change a workflow, even on its own branch", "PUT", "contents/.github/workflows/trial.yml",
        {"message": "Trial", "content": base64.b64encode(b"on: push\n").decode(), "branch": TRIAL}, "workflow|not accessible",
    )
    now = [ask("GET", f"git/ref/heads/{name}")[1]["object"]["sha"] for name in ("main", "results")]
    locks.check(now == [main, results], "After all that, main and the results are what they were")


# --- From inside a test machine ---------------------------------------------

# Tries addresses from a list, and prints for each if a connection was made and what came back.
# "udp" only sends. The other end knows if it arrived.
REACH = r"""
import json, socket, sys
for kind, host, port, word in json.loads(sys.argv[1]):
    came = ""
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM) as s:
            s.settimeout(4)
            s.connect((host, port))
            s.sendall(word.encode())
            came = "connected"
            if kind == "tcp":
                said = b""
                while len(said) < 2000 and (more := s.recv(200)):
                    said += more
                came = said.decode(errors="replace") or came
    except OSError as e:
        came = came or f"no: {type(e).__name__}"
    print(json.dumps(came))
"""

# The same three requests on GitHub's machine and in the test machine
WEB = r"""
import json, sys, urllib.error, urllib.request
for method, url in json.loads(sys.argv[1]):
    try:
        data = b"{}" if method == "POST" else None
        request = urllib.request.Request(url, data, {"User-Agent": "tested-last-night"}, method=method)
        with urllib.request.urlopen(request, timeout=30) as answer:
            print(json.dumps([answer.status, ""]))
    except urllib.error.HTTPError as e:
        print(json.dumps([e.code, ""]))
    except OSError as e:
        print(json.dumps([0, f"nobody, {getattr(e, 'reason', e)!r}"]))
"""

INFORMATION = [  # Where clouds tell a machine about itself, sometimes with keys
    ("the cloud's information service", "169.254.169.254", 80),
    ("Azure's service for its machines", "168.63.129.16", 80),
    ("Azure's settings for its machines", "168.63.129.16", 32526),
    ("AWS's service for containers", "169.254.170.2", 80),
]


def own_address():
    """The address GitHub's machine has on its own network."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # Only picks a way out. Nothing is sent
        return s.getsockname()[0]


def listening():
    """Every TCP port a program on this computer listens on."""
    ports = set()
    for name in ("tcp", "tcp6"):
        for line in Path("/proc/net", name).read_text().splitlines()[1:]:
            parts = line.split()
            if parts[3] == "0A":
                ports.add(int(parts[1].rsplit(":", 1)[1], 16))
    return sorted(ports)


class Greeter:
    """A small web server and a UDP port on GitHub's machine, for the test machine to try and reach."""

    def __init__(self, address):
        self.word, self.address, self.heard = secrets.token_hex(8), address, []
        word = self.word.encode()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(word)

            def log_message(self, *_):
                pass

        family = socket.AF_INET6 if ":" in address else socket.AF_INET

        class Server(http.server.ThreadingHTTPServer):
            address_family = family

        self.web = Server((address, 0), Handler)
        self.udp = socket.socket(family, socket.SOCK_DGRAM)
        self.udp.bind((address, 0))
        self.ports = self.web.server_address[1], self.udp.getsockname()[1]

    def __enter__(self):
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        threading.Thread(target=self.listen, daemon=True).start()
        return self

    def listen(self):
        try:
            while True:
                self.heard.append(self.udp.recv(200).decode(errors="replace"))
        except OSError:
            pass  # Closed

    def __exit__(self, *_):
        self.web.shutdown()
        self.web.server_close()
        self.udp.close()


GET = "GET / HTTP/1.0\r\n\r\n"


def inside(machine, code, *args, sudo=False, timeout=120):
    """Run some Python in the test machine. Returns what it printed."""
    command = ("sudo " if sudo else "") + shlex.join(["python3", "-c", code, *args])
    done = machine.run(command, timeout=timeout)
    if done.returncode:
        raise MachineError(f"a script in the test machine ended with code {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout


def here(code, *args):
    return subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, timeout=120, check=True).stdout


def reach(machine, tries):
    """Try some addresses, from the test machine or, without one, from GitHub's machine."""
    said = inside(machine, REACH, json.dumps(tries), timeout=300) if machine else here(REACH, json.dumps(tries))
    return [json.loads(line) for line in said.splitlines()]


def check_reach(locks, machine):
    """What the test machine can reach on GitHub's side. QEMU has two addresses that stand for GitHub's machine."""
    own = own_address()
    has_v6 = "for _ in $(seq 20); do grep -q '^fec0' /proc/net/if_inet6 && exit 0; sleep 1; done; exit 1"
    locks.check(machine.run(has_v6, timeout=40).returncode == 0, "The test machine has IPv6, so that gets tried too")
    with Greeter("127.0.0.1") as local, Greeter("::1") as local6, Greeter(own) as private:
        for greeter, address, claim in (
            (local, "10.0.2.2", "It can't reach a program that only GitHub's machine can use"),
            (local6, "fec0::2", "It can't reach one over IPv6 either"),
            (private, own, "It can't reach one on GitHub's private network"),
        ):
            web, udp = greeter.ports
            came = reach(None, [("tcp", greeter.address, web, GET), ("udp", greeter.address, udp, "from here")])
            tried = reach(machine, [("tcp", address, web, GET), ("udp", address, udp, "from inside")])
            time.sleep(1)  # Give anything sent over UDP time to arrive
            locks.check(greeter.word in came[0] and "from here" in greeter.heard, "GitHub's machine reaches its own test program")
            through = [kind for kind, open_ in (("TCP", not tried[0].startswith("no: ")), ("UDP", "from inside" in greeter.heard)) if open_]
            locks.check(not through, claim, f"It got through over {' and '.join(through)}")

    ports = listening()
    tries = [("tcp", address, port, GET) for port in ports for address in ("10.0.2.2", "fec0::2")]
    got = sorted({port for (_, _, port, _), answer in zip(tries, reach(machine, tries), strict=True) if not answer.startswith("no: ")})
    locks.check(not got, f"It can't reach any of the {len(ports)} other ports in use on GitHub's machine", f"It reached {got}")

    tries = [("tcp", address, port, GET) for _, address, port in INFORMATION]
    for (name, _, _), theirs, answer in zip(INFORMATION, reach(None, tries), reach(machine, tries), strict=True):
        note = "doesn't answer" if theirs.startswith("no: ") else "answers"
        locks.check(answer.startswith("no: "), f"It can't reach {name}, which {note} on GitHub's machine", "It got through")


def check_repo_from_inside(locks, machine, repo):
    git = f"https://github.com/{repo}.git/info/refs?service="
    tries = [("GET", git + "git-upload-pack"), ("GET", git + "git-receive-pack"), ("POST", f"{API}/repos/{repo}/git/blobs")]
    for wait in (5, 20, 0):
        read, push, change = (json.loads(line) for line in inside(machine, WEB, json.dumps(tries)).splitlines())
        if not any(code in (0, 429) or code >= 500 for code, _ in (read, push, change)):
            break
        time.sleep(wait)  # GitHub is down or busy
    for (code, why), right, claim in (
        (read, (200,), "The test machine can read the public repo"),
        (push, (401,), "It can't push to it without a login"),
        (change, (401, 403, 404), "It can't change it any other way"),
    ):
        locks.check(code in right, claim, f"The answer was {code}{why and ': ' + why}")


def check_keys_inside(locks, machine):
    """Plant a key in a file and in a program's environment, and search the whole disk once."""
    key = fake_key()
    spot = "/var/tmp/planted.txt"
    command = f"umask 077; echo key={key} > {spot}; sudo env PLANTED={key} {shlex.join(search_command(['/']))}"
    done = machine.run(command, timeout=900)
    if done.returncode:
        raise MachineError(f"the search in the test machine ended with code {done.returncode}: {done.stderr.strip()[-300:]}")
    own = fingerprint(key_body((machine.folder / "host").read_text()))
    planted = {spot: fingerprint(key), "the variable PLANTED": fingerprint(key)}
    finds = read_finds(done.stdout)
    locks.check(any(print_ == own for _, _, print_ in finds), "The search finds the machine's own throwaway key")
    check_finds(locks, finds, planted, {own}, "the test machine, apart from its own throwaway key")


def check_machine(system, repo):
    locks = Locks()
    print(f"A blank {system} machine")
    with tempfile.TemporaryDirectory(prefix="images-") as images:
        try:
            image, _ = fetch_image(system, images)
        except MachineError as e:
            print(scrub(f"{e}. Trying the image once more"))
            image, _ = fetch_image(system, images)
        with Machine(image) as machine:
            try:
                machine.wait_for_login()
                machine.wait_for_setup()
                check_reach(locks, machine)
                check_repo_from_inside(locks, machine, repo)
                check_keys_inside(locks, machine)
            except Exception:
                print(machine.console())
                raise
    left = leftovers()
    locks.check(not left, "Nothing is left behind", "; ".join(left))
    return locks


def main(args):
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.pop("JOB_TOKEN", None)
    if not repo:
        sys.exit("This tests a job on GitHub, so it only runs there")
    try:
        if args == ["job"] and token:
            return check_job(repo, token).verdict()
        if args == ["keys"] and token:
            return check_job(repo, token, {"files": CHANGES["files"]}).verdict()
        if args == ["bot"] and token:
            return check_bot(repo, token).verdict()
        if args == ["rules"]:
            return check_rules(repo, token).verdict()
        if len(args) == 2 and args[0] == "machine" and args[1] in SYSTEMS:
            return check_machine(args[1], repo).verdict()
    except Exception:  # A test that breaks proves nothing, so it can't count as a pass
        print(harmless(scrub(traceback.format_exc())) + "\nFAIL: the test itself broke")
        return 2
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
