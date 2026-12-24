"""Step 2's proof: start a blank machine, log in, restart it and delete it.

    python3 runner/trial.py run debian-13 result.json
    python3 runner/trial.py table results 10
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
    expect(done.returncode == 0, f"{command!r} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def trial(system):
    row = {
        "system": system, "cloud": cloud(), "download": None, "login": None,
        "setup": None, "restart": None, "deleted": False, "left": None, "ok": False, "error": None,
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

                found = ask(machine, '. /etc/os-release; echo "$ID $VERSION_ID"')
                expect(found == " ".join(SYSTEMS[system]["os"]), f"wrong system: {found}")
                ask(machine, "sudo cloud-init status --wait", timeout=300)
                row["setup"] = round(time.monotonic() - began, 1)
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
            row["deleted"] = machine.process.poll() is not None and not machine.folder.exists()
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


def table(rows):
    def seconds(value):
        return "no" if value is None else f"{value} s"

    lines = [
        "| Run | System | Cloud | Image download | Time until login | Setup finished | Restart | Deleted | Left behind | Result |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for number, r in enumerate(rows, 1):
        left = "not checked" if r["left"] is None else "; ".join(r["left"]) or "nothing"
        lines.append(
            f"| {number} | {r['system']} | {r['cloud']} | {seconds(r['download'])} | {seconds(r['login'])} "
            f"| {seconds(r['setup'])} | {seconds(r['restart'])} | {'yes' if r['deleted'] else 'no'} | {left} "
            f"| {'pass' if r['ok'] else 'FAIL: ' + str(r['error'])} |"
        )
    return "\n".join(lines)


def main(args):
    if len(args) == 3 and args[0] == "run" and args[1] in SYSTEMS:
        # A cancelled job gets SIGTERM. Turn it into an exit, so the machine is still deleted.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        row = trial(args[1])
        Path(args[2]).write_text(json.dumps(row))
        print(table([row]))
        return 0 if row["ok"] else 1
    if len(args) == 3 and args[0] == "table":
        rows = [json.loads(p.read_text()) for p in sorted(Path(args[1]).rglob("*.json"))]
        print(table(rows))
        passed = sum(r["ok"] for r in rows)
        print(f"\n{passed} of {args[2]} runs passed.")
        return 0 if passed == len(rows) == int(args[2]) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
