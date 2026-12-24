"""Test the runner on real blank machines, with the practice guides in tests/guides.

    python3 tests/on_machine.py debian-13 results

One guide has to pass. The others each have a known fault, and the runner has to
find it in the right place. None of them uses Caddy's package source.
"""

import json
import signal
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "runner"))

from machine import SYSTEMS, fetch_image
from run import Log, test

# For each guide: the outcome, the step where it breaks and the check that fails
EXPECTED = {
    "works": ("pass", None, None),
    "open-port": ("fail", "Forget the firewall", "Other ports are blocked"),
    "locked-out": ("fail", "Turn on the firewall", "Other ports are blocked"),
    "gone-after-restart": ("fail", "Put a page online", "The page is back after a restart"),
}


def main(system, out):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    good = True
    with tempfile.TemporaryDirectory(prefix="images-") as images:
        image = fetch_image(system, images)
        for name, expected in EXPECTED.items():
            folder = Path(out) / name
            folder.mkdir(parents=True, exist_ok=True)
            log = Log(folder / "log.txt")
            result = test(system, HERE / "guides" / name, log, image=image)
            (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
            failure = result["failure"] or {}
            found = (result["outcome"], failure.get("step"), failure.get("check"))
            log.say(f"{'AS EXPECTED' if found == expected else f'WRONG, expected {expected}'}: {name}\n")
            log.close()
            good = good and found == expected
    return 0 if good else 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in SYSTEMS:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
