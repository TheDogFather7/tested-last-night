"""Tells a network failure from a broken guide.

When a guide breaks, `signs` looks through what its commands printed for the
messages apt, curl and wget give when a server can't be reached or can't answer.
Those messages alone don't settle it. A guide can cut its own server off from
the internet, or use an address that doesn't exist. So `judge` tries the same
address from two places while the test machine is still up: from outside it, and
from inside.

    The address doesn't exist, or it's the wrong one    the guide is broken
    It can't be reached from outside either             outage
    Outside it works, inside it doesn't                 the guide is broken
    It works from both, so the trouble has passed       outage

A server that answers but refuses to help is an outage by itself. "Not found" is
never a network failure. A dead link is a broken guide.
"""

import ipaddress
import re
import shlex
import subprocess
from dataclasses import dataclass
from urllib.parse import urlsplit

from machine import ADDRESS, GUARD, scrub

# Answers that mean the server won't help right now. Caddy's download server gave 402 when its quota
# ran out in October 2026, and 403 to addresses it had blocked for heavy use. GitHub's machines share theirs
BUSY = {402, 403, 408, 425, 429}

# curl's exit codes for a server it couldn't reach, or lost on the way
CURL_CODES = {5, 6, 7, 16, 18, 28, 35, 52, 55, 56, 60, 92}

# The reasons apt gives. It has others for a source that's wrong, and those are the guide's problem
APT_CONNECTION = re.compile(
    r"resolv|connect|connection|timed out|timeout|handshake|certificate|TLS|SSL|"
    r"reading from server|sending|closed|undetermined error|unreachable", re.I
)
APT_SERVER = re.compile(r"mirror sync in progress|unexpected size|hash sum mismatch|is expired|is not valid yet", re.I)

URL = re.compile(r"https?://[^\s'\"<>|()\\]+")


@dataclass
class Sign:
    """Something a command printed that points to the network."""

    said: str
    urls: list  # The addresses it could be about
    busy: bool = False  # The server itself said it can't help
    proof: bool = False  # It may be about something else, so it only counts if the server is down right now
    step: str | None = None


def is_busy(code):
    return code in BUSY or code >= 500


def outside(url):
    """Whether an address is on the internet, not on the test machine or its own network."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    try:
        return host != ADDRESS and ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host.strip(".") and not host.endswith((".localhost", ".localdomain"))


def address_of(host, port, urls):
    """The address a message is about, when it only names the host."""
    for url in urls:
        if urlsplit(url).hostname == host.lower():
            return url
    if port in (None, "443"):
        return f"https://{host}/"
    return f"http://{host}/" if port == "80" else f"http://{host}:{port}/"


HOST = r"[‘'\"]?([\w-]+(?:\.[\w-]+)*)[’'\"]?"


def tidy(urls):
    """The ones on the internet, each once, without the full stop that can follow one."""
    return list(dict.fromkeys(url for url in (u.rstrip(".,;:") for u in urls) if outside(url)))


def apt_sources(output, lines="Err"):
    """The servers apt says it used. On Debian its last message only names a list of them, as mirror+file:/etc/..."""
    return re.findall(rf"^\s*(?:{lines}):\d+ (https?://\S+)", output, re.M)


def signs(command, output, stuck=False, worked=False):
    """Everything in a command's output that points to the network."""
    found = []
    in_command = tidy(URL.findall(command))
    # With an address of its own in there too, curl may be talking about that one
    local = bool(re.search(r"--resolve|--connect-to|\blocalhost\b", command)) or any(
        not outside(url.rstrip(".,;:")) for url in URL.findall(command)
    )

    def add(said, urls, **more):
        if urls := tidy(urls):
            found.append(Sign(scrub(said.strip())[:300], urls, **more))

    for line in output.splitlines():
        if m := re.search(r"\bRelease file for (https?://\S+) is (?:expired|not valid yet)", line):
            add(line, [m[1]], busy=True)
        elif worked and "Failed to fetch" not in line:
            continue  # `apt update` can miss a source and still report success. Anything else that worked is fine
        elif m := re.search(r"curl: \((\d+)\) (.*)", line):
            code, text = int(m[1]), m[2]
            if answer := re.search(r"returned error: (\d{3})", text):
                if is_busy(int(answer[1])):
                    add(m[0], in_command, busy=True, proof=local)
            elif code in CURL_CODES:
                named = re.search(rf"(?:resolve host:?|connect to|connection to) {HOST}(?:(?: port |:)(\d+))?", text, re.I)
                add(m[0], [address_of(named[1], named[2], in_command)] if named else in_command, proof=local)
        elif m := re.search(r"\bFailed to fetch (\S+)\s+(.*)", line):
            url, text = m[1], m[2]
            urls = [url] if URL.match(url) else apt_sources(output) or apt_sources(output, "Ign|Hit|Get")
            named = re.search(rf"(?:resolving|resolve|connect to|connection to) {HOST}(?::(\d+))?", text, re.I)
            if answer := re.match(r"(\d{3})\b", text):
                if is_busy(int(answer[1])):
                    add(m[0], urls, busy=True)
            elif APT_SERVER.search(text):
                add(m[0], urls, busy=True)
            elif APT_CONNECTION.search(text):
                add(m[0], [address_of(named[1], named[2], urls)] if named else urls)
        elif m := re.search(rf"wget: unable to resolve host address {HOST}", line):
            add(m[0], [address_of(m[1], None, in_command)])
        elif m := re.search(rf"Connecting to {HOST} .*failed: .*", line):  # wget's too
            if "... connected." not in output:  # Often only IPv6 fails, and the next address works
                add(m[0], [address_of(m[1], None, in_command)])
        elif m := re.search(r"\bERROR (\d{3}): ", line):
            if is_busy(int(m[1])):
                add(line, in_command, busy=True)
        elif "wget" in command and re.search(r"^failed: |Unable to establish SSL connection|cannot verify .* certificate", line):
            add(line, in_command)
    if stuck:
        # apt shows what it's waiting for on its last line. curl can wait without a word
        last = output.splitlines()[-1] if output else ""
        named = re.findall(rf"Connecting to {HOST}", last)
        if re.search(r"\d ?[kMG]?B/s", last):  # apt only shows a speed while it's downloading
            add("The download was too slow", apt_sources(output, "Get")[-1:], busy=True)
        else:
            add("It never finished", [address_of(host, None, in_command) for host in named] or in_command, proof=True)
    elif not worked and not output.strip() and re.search(r"\b(curl|wget)\b", command):
        add("It failed without a message", in_command, proof=True)
    return found


# --- Trying an address ------------------------------------------------------

# This runs on GitHub's machine and inside the test machine, so both try in the same way
PROBE = """
import socket, ssl, sys, urllib.error, urllib.request
socket.setdefaulttimeout(10)
try:
    with urllib.request.urlopen(sys.argv[1]) as answer:
        answer.read(1)
        print("answered", answer.status)
except urllib.error.HTTPError as e:
    print("answered", e.code)
except Exception as e:
    reason = getattr(e, "reason", e)
    gone = isinstance(reason, socket.gaierror) and reason.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None))
    # 62 and 64: the certificate is for another name or address, so this is some other server
    gone = gone or isinstance(reason, ssl.SSLCertVerificationError) and reason.verify_code in (62, 64)
    print("no such name" if gone else f"no answer: {type(reason).__name__}: {reason}")
"""

WORKS, DOWN, REFUSED, NO_NAME = "it works", "it can't be reached", "it refuses to help", "no such address"


def reading(said):
    """What a probe's one line means."""
    if m := re.match(r"answered (\d+)", said):
        return REFUSED if is_busy(int(m[1])) else WORKS
    return NO_NAME if said.startswith("no such name") else DOWN


FENCED = ["sudo", "-n", "-u", GUARD, "--", "python3"]


def from_here(url):
    """Try an address from GitHub's machine.

    The address can come from something a test machine printed. So this runs as QEMU's user, and
    the fence keeps it on the internet, even if a name or a redirect points somewhere closer.
    """
    try:
        done = subprocess.run(
            [*FENCED, "-I", "-c", PROBE, url], capture_output=True, text=True, timeout=60,
        )
    except subprocess.TimeoutExpired:
        return DOWN
    return reading(done.stdout.strip())


def from_inside(machine, url):
    try:
        done = machine.run(f"python3 -c {shlex.quote(PROBE)} {shlex.quote(url)}", timeout=60)
    except subprocess.TimeoutExpired:
        return DOWN
    return reading(done.stdout.strip())


def judge(found, machine):
    """Decide which signs are an outage. Returns what to save about each one."""
    tried, judged = {}, []

    def attempt(url):
        """Try each server once, however many of its addresses came up."""
        server = tuple(urlsplit(url)[:2])
        if server not in tried:
            here = from_here(url)
            # The answer from inside only matters if the server is up
            tried[server] = {"url": url, "outside": here, "inside": from_inside(machine, url) if here == WORKS else None}
        return tried[server]

    for sign in found[:10]:  # When everything is down, apt prints many
        sure = sign.busy and not sign.proof  # The server said so itself
        tries = [] if sure else [attempt(url) for url in sign.urls[:3]]
        outage = sure or any(
            t["outside"] in (DOWN, REFUSED) or t["inside"] == REFUSED or (t["inside"] == WORKS and not sign.proof)
            for t in tries
        )
        judged.append({"step": sign.step, "said": sign.said, "urls": sign.urls, "tried": tries, "outage": outage})
    return judged
