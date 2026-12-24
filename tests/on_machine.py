"""Test the runner on real blank machines, with the practice guides in tests/guides.

    python3 tests/on_machine.py debian-13 works results

One guide has to pass. The others each have a known fault, and the runner has to
find it in the right place. None of them uses Caddy's package source.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "runner"))

from machine import SYSTEMS
from run import main as main_of_runner

# For each guide: the outcome, the step where it breaks and the check that fails
EXPECTED = {
    "works": ("pass", None, None),
    "open-port": ("fail", "Forget the firewall", "Other ports are blocked"),
    "locked-out": ("fail", "Turn on the firewall", "Other ports are blocked"),
    "gone-after-restart": ("fail", "Put a page online", "The page is back after a restart"),
}


def main(system, name, out):
    main_of_runner(["test", system, str(HERE / "guides" / name), out])
    result = json.loads((Path(out) / "result.json").read_text(encoding="utf-8"))
    failure = result["failure"] or {}
    found = (result["outcome"], failure.get("step"), failure.get("check"))
    print("AS EXPECTED" if found == EXPECTED[name] else f"WRONG: expected {EXPECTED[name]}")
    return 0 if found == EXPECTED[name] else 1


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] not in SYSTEMS or sys.argv[2] not in EXPECTED:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
