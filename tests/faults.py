"""Five ways a guide breaks when the world around it changes.

Each one is a small change to the practice guide in tests/guides/web-server, which works. `plant` writes a copy of
that guide with one of them in it. Nothing in the copy says what's wrong, so the repairer can be tested on it too.
"""

from dataclasses import dataclass
from pathlib import Path

GUIDE = Path(__file__).resolve().parent / "guides" / "web-server"


@dataclass
class Fault:
    old: str  # What the working guide says
    new: str  # What the broken one says
    step: str  # Where the guide first fails
    shows: tuple  # The real error. The report has to show every one of these
    check: str | None = None  # The check that fails, if it isn't a command


FAULTS = {
    # `netcat` was a package until Debian 11 and Ubuntu 22.04. Now it's only a name that two others share
    "renamed-package": Fault(
        "netcat-openbsd", "netcat", "Install the tools",
        ("$ sudo apt install curl netcat ufw", "Package 'netcat' has no installation candidate"),
    ),
    # Until Debian 13 came out, this was the address. Debian 12 had separate release notes for each type of processor
    "dead-link": Fault(
        "/stable/release-notes.en.txt", "/stable/amd64/release-notes.en.txt", "Get a file to share",
        (
            "$ curl -fsSL -o /tmp/release-notes.txt https://www.debian.org/releases/stable/amd64/release-notes.en.txt",
            "The requested URL returned error: 404",
        ),
    ),
    # apt asked this until version 3
    "changed-prompt": Fault(
        "`Continue? [Y/n]`", "`Do you want to continue? [Y/n]`", "Install Caddy",
        ("$ sudo apt install caddy", "'Continue? [Y/n]'", "The guide expects 'Do you want to continue? [Y/n]'"),
    ),
    # Caddy 1 had this word. Caddy 2 doesn't know it, and only says so in the server's own log
    "changed-config": Fault(
        "encode gzip", "gzip", "Tell Caddy to serve it",
        ("$ sudo systemctl reload caddy", "/etc/caddy/Caddyfile:3: unrecognized directive: gzip"),
    ),
    # Nothing goes wrong until the firewall is on, one step later. The guide's checks.toml doesn't list this step as
    # required, or the format checker would find the fault before a run does
    "missing-step": Fault(
        "### Let visitors in\n\nAllow web traffic through the firewall:\n\n```bash\nsudo ufw allow 80/tcp\n```\n\n", "",
        "Turn on the firewall",
        ("The page at http://server/ didn't load from outside", "The server itself can open it"),
        check="The page loads from outside",
    ),
}


def plant(name, folder):
    """Write a copy of the practice guide with one fault in it. Returns the copy's folder."""
    fault, copy = FAULTS[name], Path(folder) / GUIDE.name
    copy.mkdir(parents=True)
    text = (GUIDE / "guide.md").read_text(encoding="utf-8")
    if fault.old not in text:
        raise ValueError(f"the practice guide doesn't say {fault.old!r} anymore")
    (copy / "guide.md").write_text(text.replace(fault.old, fault.new), encoding="utf-8", newline="\n")
    (copy / "checks.toml").write_bytes((GUIDE / "checks.toml").read_bytes())
    return copy
