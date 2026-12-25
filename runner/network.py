"""Tells a network failure from a broken guide.

When a guide breaks, `signs` looks through what its commands printed for the
messages apt, curl and wget give when a server can't be reached or can't answer.
Those messages alone don't settle it. A guide can cut its own server off from
the internet, or use an address that doesn't exist. So `judge` tries the same
address from two places while the test machine is still up: from outside it, and
from inside.

    The address doesn't exist                       the guide is broken
    It can't be reached from outside either         outage
    Outside it works, inside it doesn't             the guide is broken
    It works from both, so the trouble has passed   outage

A server that answers but refuses to help is an outage by itself. "Not found" is
never a network failure. A dead link is a broken guide.
"""

import ipaddress
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit

from machine import ADDRESS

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
APT_SERVER = re.compile(r"mirror sync in progress|unexpected size|hash sum mismatch", re.I)

URL = re.compile(r"https?://[^\s'\"<>|()\\]+")


@dataclass
class Sign:
    """Something a command printed that points to the network."""

    said: str
    urls: list  # The addresses it could be about
    busy: bool = False  # The server itself said it can't help
    stuck: bool = False  # Nothing was said. The command just never finished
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
        return "." in host.strip(".") and not host.endswith(".localhost")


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


def signs(command, output, stuck=False):
    """Everything in a command's output that points to the network."""
    found = []
    in_command = tidy(URL.findall(command))

    def add(said, urls, **more):
        if urls := tidy(urls):
            found.append(Sign(said.strip()[:300], urls, **more))

    for line in output.splitlines():
        if m := re.search(r"curl: \((\d+)\) (.*)", line):
            code, text = int(m[1]), m[2]
            if code == 22:
                answer = re.search(r"error: (\d{3})", text)
                if answer and is_busy(int(answer[1])):
                    add(m[0], in_command, busy=True)
            elif code in CURL_CODES:
                named = re.search(rf"(?:resolve host:?|connect to|connection to) {HOST}(?:(?: port |:)(\d+))?", text, re.I)
                add(m[0], [address_of(named[1], named[2], in_command)] if named else in_command)
        elif m := re.search(r"\bFailed to fetch (\S+)\s+(.*)", line):
            url, text = m[1], m[2]
            named = re.search(rf"(?:resolving|resolve|connect to|connection to) {HOST}(?::(\d+))?", text, re.I)
            if answer := re.match(r"(\d{3})\b", text):
                if is_busy(int(answer[1])):
                    add(m[0], [url], busy=True)
            elif APT_SERVER.search(text):
                add(m[0], [url], busy=True)
            elif APT_CONNECTION.search(text):
                add(m[0], [address_of(named[1], named[2], [url])] if named else [url])
        elif m := re.search(rf"wget: unable to resolve host address {HOST}", line):
            add(m[0], [address_of(m[1], None, in_command)])
        elif m := re.search(rf"Connecting to {HOST} .*failed: .*", line):  # wget's too
            add(m[0], [address_of(m[1], None, in_command)])
        elif m := re.search(r"\bERROR (\d{3}): ", line):
            if is_busy(int(m[1])):
                add(line, in_command, busy=True)
    if stuck:
        # apt shows what it's waiting for on its last line. curl can wait without a word
        last = output.splitlines()[-1] if output else ""
        named = re.findall(rf"Connecting to {HOST}", last)
        add("It never finished", [address_of(host, None, in_command) for host in named] or in_command, stuck=True)
    return found


# --- Trying an address ------------------------------------------------------

# This runs on GitHub's machine and inside the test machine, so both try in the same way
PROBE = """
import socket, sys, urllib.error, urllib.request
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
    print("no such name" if gone else f"no answer: {type(reason).__name__}: {reason}")
"""

WORKS, DOWN, NO_NAME = "it works", "it can't be reached", "no such address"


def reading(said):
    """What a probe's one line means."""
    if m := re.match(r"answered (\d+)", said):
        return DOWN if is_busy(int(m[1])) else WORKS
    return NO_NAME if said.startswith("no such name") else DOWN


def from_here(url):
    try:
        done = subprocess.run([sys.executable, "-c", PROBE, url], capture_output=True, text=True, timeout=60)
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
        tries = [] if sign.busy else [attempt(url) for url in sign.urls[:3]]
        # A command that got stuck without a word may be waiting for something else, so that one needs proof
        outage = sign.busy or any(
            t["outside"] == DOWN or (t["inside"] == WORKS and not sign.stuck) for t in tries
        )
        judged.append({"step": sign.step, "said": sign.said, "urls": sign.urls, "tried": tries, "outage": outage})
    return judged
