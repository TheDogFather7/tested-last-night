"""Save the results of a night on the `results` branch.

    python3 runner/save.py downloaded

It runs in a job of its own. That job may write to the repo, so it never starts a
test machine and never runs anything it downloaded. The results come from jobs that
did run a guide, so this takes over only the fields it knows, and only if they make
sense. It works out the guide's version itself.

Each result is a file of its own, and none is ever changed:

    caddy/debian-13/2026-12-26-51706612021-1.json
"""

import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from locks import API, call
from machine import SYSTEMS, harmless, scrub
from run import excerpt, fingerprint, passed

GUIDES = Path(__file__).resolve().parent.parent / "guides"
BRANCH = "results"
LONGEST = 2000  # Characters of any one text


class Refused(Exception):
    """The result doesn't make sense, so it isn't saved."""


def need(good, why):
    if not good:
        raise Refused(why)


def text(value, longest=LONGEST):
    """A text, or nothing. Long ones lose their middle."""
    need(value is None or isinstance(value, str), "a text isn't a text")
    if value is None:
        return None
    value = excerpt(value)
    half = longest // 2
    return value if len(value) <= longest else f"{value[:half]}\n[...]\n{value[-half:]}"


def moment(value, now):
    """A time from the last day, in UTC."""
    try:
        when = datetime.fromisoformat(value)
        need(now - timedelta(days=1) <= when <= now + timedelta(minutes=5), "its time isn't from the last day")
    except (TypeError, ValueError) as e:  # Not a time, or one without a time zone
        raise Refused("its time isn't a time") from e
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def record(result, version, run, now, guides=GUIDES):
    """What to save about one result. Raises Refused if it doesn't make sense."""
    need(isinstance(result, dict), "it isn't a result")
    guide, system, outcome = result.get("guide"), result.get("system"), result.get("outcome")
    need(guide in [folder.name for folder in guides.iterdir() if folder.is_dir()], "no guide has that name")
    need(system in SYSTEMS, "no system has that name")
    need(outcome in ("pass", "fail", "outage"), "no such outcome")
    need(result.get("version") == version, "it's about another version of the guide")
    saved = {
        "guide": guide, "system": system, "outcome": outcome,
        "started": moment(result.get("started"), now), "finished": moment(result.get("finished"), now),
        "version": version, "image": None, "failure": None, "outage": None, "run": run,
    }
    if image := result.get("image"):
        saved["image"] = {"name": text(image.get("name"), 200), "checksum": text(image.get("checksum"), 200)}
    if outcome == "pass" and not passed(result):
        saved["outcome"], saved["outage"] = "outage", {"kind": "machine", "problem": "the leftovers check didn't agree", "step": None}
    elif outcome == "fail":
        failure = result.get("failure")
        need(isinstance(failure, dict), "it failed without saying how")
        saved["failure"] = {name: text(failure.get(name)) for name in ("step", "check", "command", "problem", "output")}
        line = failure.get("line")
        saved["failure"]["line"] = line if type(line) is int else None
        saved["failure"]["after_restart"] = failure.get("after_restart") is True
    elif outcome == "outage":
        outage = result.get("outage")
        need(isinstance(outage, dict), "it was an outage without saying which")
        need(outage.get("kind") in ("download", "machine", "runner", "stopped"), "no such kind of outage")
        saved["outage"] = {"kind": outage["kind"], "problem": text(outage.get("problem")), "step": text(outage.get("step"))}
    return saved


def put(repo, token, path, saved, wait=time.sleep):
    """Add one file to the branch. Another run can be saving at the same moment, so it tries a few times."""
    body = {
        "message": f"{saved['guide']} on {saved['system']}: {saved['outcome']}", "branch": BRANCH,
        "content": base64.b64encode((json.dumps(saved, indent=2) + "\n").encode()).decode(),
    }
    for turn in range(6):
        if turn:
            wait(2 ** turn)
        code, answer = call("PUT", f"{API}/repos/{repo}/contents/{path}", token, body)
        if code == 201:
            return
        if code not in (0, 409) and code < 500:
            break
    raise Refused(f"GitHub answered {code}: {answer[:200]}")


def main(args):
    if len(args) != 1:
        print(__doc__)
        return 2
    env = os.environ
    repo, token = env["GITHUB_REPOSITORY"], env.pop("JOB_TOKEN")
    number, turn = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
    now = datetime.now(timezone.utc)
    files, bad = sorted(Path(args[0]).rglob("result.json")), 0
    for file in files:
        try:
            need(file.stat().st_size < 50_000_000, "it's far too big")
            result = json.loads(file.read_text(encoding="utf-8"))
            need(isinstance(result, dict), "it isn't a result")
            name = result.get("guide")
            need(isinstance(name, str) and re.fullmatch(r"[a-z0-9-]+", name) and (GUIDES / name).is_dir(), "no guide has that name")
            saved = record(result, fingerprint(GUIDES / name), f"https://github.com/{repo}/actions/runs/{number}", now)
            path = f"{saved['guide']}/{saved['system']}/{saved['started'][:10]}-{number}-{turn}.json"
            put(repo, token, path, saved)
            print(f"Saved {path}: {saved['outcome']}")
        except (Refused, ValueError, AttributeError, OSError) as e:
            bad += 1
            print(harmless(scrub(f"Not saved, {file}: {e}")))
    if not files:
        print("There's nothing to save")
    return 1 if bad or not files else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
