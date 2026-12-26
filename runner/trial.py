"""The proof that blank machines work: start one, log in, restart it and delete it.

    python3 runner/trial.py run debian-13 result.json
    python3 runner/trial.py record result.json success
    python3 runner/trial.py table results 10

`record` adds the verdict of the separate leftovers check. A run without that
verdict never counts as a pass.
"""

import json
import signal
import sys
import tempfile
import time
from pathlib import Path

from machine import SYSTEMS, Machine, MachineError, fetch_image, file_sum, leftovers, scrub

MARKER = "/home/reader/i-was-here"


def cloud():
    """Which cloud GitHub put this job on, from the computer's maker."""
    try:
        maker = Path("/sys/class/dmi/id/sys_vendor").read_text().strip()
    except OSError:
        return "unknown"
    return {"Amazon EC2": "AWS", "Microsoft Corporation": "Azure"}.get(maker, "unknown")


def expect(ok, message):
    if not ok:
        raise MachineError(message)


def ask(machine, command, timeout=60):
    done = machine.run(command, timeout=timeout)
    expect(done.returncode == 0, f"{command!r} failed with code {done.returncode}: {done.stderr or done.stdout}")
    return done.stdout.strip()


def trial(system):
    row = {
        "system": system, "cloud": cloud(), "download": None, "login": None,
        "setup": None, "restart": None, "deleted": False, "left": None, "second_check": None,
        "ok": False, "error": None,
    }
    machine = None
    try:
        with tempfile.TemporaryDirectory(prefix="images-") as images:
            began = time.monotonic()
            image, published = fetch_image(system, images)
            row["download"] = round(time.monotonic() - began, 1)

            machine = Machine(image)
            try:
                began = time.monotonic()
                machine.start()
                first = machine.wait_for_login()
                row["login"] = round(time.monotonic() - began, 1)

                machine.wait_for_setup()
                row["setup"] = round(time.monotonic() - began, 1)

                found = ask(machine, '. /etc/os-release; echo "$ID $VERSION_ID"')
                expect(found == " ".join(SYSTEMS[system]["os"]), f"wrong system: {found}")
                ask(machine, f"test ! -e {MARKER} && touch {MARKER} && sync")

                began = time.monotonic()
                second = machine.restart()
                row["restart"] = round(time.monotonic() - began, 1)
                expect(second != first, "the machine never restarted")
                ask(machine, f"test -e {MARKER}")
            except BaseException:
                print(machine.console())
                raise
            finally:
                machine.delete()
                row["deleted"] = machine.gone
            expect(
                file_sum(image, SYSTEMS[system]["hash"]) == published,
                "the machine changed the image it started from",
            )
        row["ok"] = True
    except Exception as e:
        row["error"] = scrub(f"{type(e).__name__}: {e}")
    row["left"] = leftovers()
    row["ok"] = row["ok"] and row["deleted"] and not row["left"]
    return row


def passed(row):
    return row["ok"] and row["second_check"] == "success"


def table(rows):
    def seconds(value):
        return "no" if value is None else f"{value} s"

    def cell(value):
        return " ".join(str(value).split()).replace("|", "\\|")

    lines = [
        "| Run | System | Cloud | Image download | Time until login | Setup finished | Restart | Deleted | Left behind | Result |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for number, r in enumerate(rows, 1):
        left = "not checked" if r["left"] is None else "; ".join(r["left"]) or "nothing"
        error = r["error"] or ("something was left behind" if r["left"] else None)
        error = error or f"the second leftovers check said {r['second_check']}"
        lines.append(
            f"| {number} | {r['system']} | {r['cloud']} | {seconds(r['download'])} | {seconds(r['login'])} "
            f"| {seconds(r['setup'])} | {seconds(r['restart'])} | {'yes' if r['deleted'] else 'no'} | {cell(left)} "
            f"| {'pass' if passed(r) else 'FAIL: ' + cell(error)} |"
        )
    return "\n".join(lines)


def main(args):
    if len(args) == 3 and args[0] == "run" and args[1] in SYSTEMS:
        # A cancelled job gets SIGTERM. Turn it into an exit, so the machine is still deleted.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        row = trial(args[1])
        Path(args[2]).write_text(json.dumps(row))
        print(json.dumps(row, indent=2))
        return 0 if row["ok"] else 1
    if len(args) == 3 and args[0] == "record":
        row = json.loads(Path(args[1]).read_text())
        row["second_check"] = args[2]
        Path(args[1]).write_text(json.dumps(row))
        return 0
    if len(args) == 3 and args[0] == "table":
        rows = [json.loads(p.read_text()) for p in sorted(Path(args[1]).rglob("*.json"))]
        print(table(rows))
        good = sum(passed(r) for r in rows)
        print(f"\n{good} of {args[2]} runs passed.")
        return 0 if good == len(rows) == int(args[2]) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
