"""Test the runner on real blank machines.

    python3 tests/on_machine.py debian-13 works results

Each case has one right ending, and the runner has to reach it. Most use the
practice guides in tests/guides. The ones with "blocked" in their name cut off a
download server first, on GitHub's machine only. Only `caddy-blocked` uses the
Caddy guide, and it never reaches Caddy's server.
"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "runner"))

import run
from machine import SYSTEMS

PACKAGES = {
    # apt asks DNS where Debian's packages really are, so those two names count as well
    "debian-13": ["deb.debian.org", "security.debian.org", "debian.map.fastly.net", "debian.map.fastlydns.net"],
    "ubuntu-26.04": ["archive.ubuntu.com", "security.ubuntu.com"],
}
CADDY = ["dl.cloudsmith.io"]
NOWHERE = "192.0.2.1"  # An address that's set aside for examples, so no real server has it


@dataclass
class Case:
    outcome: str
    step: str | None = None  # Where it ends
    check: str | None = None  # The check that fails
    guide: str | None = None  # If it isn't the name of the case
    block: str | None = None  # packages or caddy
    how: str = "REJECT"  # DROP leaves whoever calls waiting, as a dead server does
    once: bool = False  # Unblock it before the second try
    tries: int = 1


CASES = {
    "works": Case("pass"),
    "open-port": Case("fail", "Forget the firewall", "Other ports are blocked"),
    "locked-out": Case("fail", "Turn on the firewall", "Other ports are blocked"),
    "gone-after-restart": Case("fail", "Put a page online", "The page is back after a restart"),
    # These two look like a network failure, but the guide is to blame
    "cuts-itself-off": Case("fail", "Download something", tries=2),
    "no-such-address": Case("fail", "Download something", tries=2),
    "blocked": Case("outage", "Install a firewall", guide="works", block="packages", tries=2),
    "blocked-silently": Case("outage", "Install a firewall", guide="works", block="packages", how="DROP", tries=2),
    "blocked-once": Case("pass", guide="works", block="packages", once=True, tries=2),
    "caddy-blocked": Case("outage", "Add Caddy's package source", guide="../../guides/caddy", block="caddy", tries=2),
}


def root(*command, **more):
    subprocess.run(["sudo", *command], check=True, stdout=subprocess.DEVNULL, **more)


def block(hosts, how):
    """Point some servers' names at an address nobody has, and refuse calls to it.

    A test machine asks this computer for names and goes through it to get out, so this covers both.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("This changes the computer it runs on, so it only works on GitHub's machines")
    lines = "".join(f"{NOWHERE} {host} # blocked on purpose\n" for host in hosts)
    root("tee", "-a", "/etc/hosts", input=lines, text=True)
    reject = ["--reject-with", "tcp-reset"] if how == "REJECT" else []
    root("iptables", "-I", "OUTPUT", "-p", "tcp", "-d", NOWHERE, "-j", how, *reject)
    print(f"Blocked on purpose: {', '.join(hosts)}", flush=True)


def unblock():
    root("sed", "-i", "/# blocked on purpose$/d", "/etc/hosts")
    print("Unblocked", flush=True)


def main(system, name, out):
    case = CASES[name]
    if case.block:
        block(CADDY if case.block == "caddy" else PACKAGES[system], case.how)
    if case.once:
        real, tries = run.attempt, []

        def attempt(*args):
            tries.append(1)
            if len(tries) == 2:
                unblock()
            return real(*args)

        run.attempt = attempt

    run.main(["test", system, str(HERE / "guides" / (case.guide or name)), out])
    result = json.loads((Path(out) / "result.json").read_text(encoding="utf-8"))
    ending = result["failure"] or result["outage"] or {}
    found = (result["outcome"], ending.get("step"), ending.get("check"), 2 if result["first_try"] else 1)
    if result["outage"]:
        found += (result["outage"]["kind"],)
    expected = (case.outcome, case.step, case.check, case.tries)
    if case.outcome == "outage":
        expected += ("download",)
    print("AS EXPECTED" if found == expected else f"WRONG: expected {expected}, not {found}")
    if page := os.environ.get("GITHUB_STEP_SUMMARY"):
        result["second_check"] = "not part of this test"
        with open(page, "a", encoding="utf-8") as f:
            f.write(f"{'As expected' if found == expected else 'WRONG'}\n\n{run.summary(result)}\n")
    return 0 if found == expected else 1


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] not in SYSTEMS or sys.argv[2] not in CASES:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
