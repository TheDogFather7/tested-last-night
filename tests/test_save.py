import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent / "runner"))

import save
from save import Refused, put, record

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
VERSION = {"guide.md": "a", "checks.toml": "b", "commit": "c"}
GOOD = {
    "guide": "caddy", "system": "debian-13", "outcome": "pass", "failure": None, "outage": None, "second_check": "success",
    "started": "2026-12-26T11:00:00+00:00", "finished": "2026-12-26T11:05:00+00:00", "version": VERSION,
    "image": {"name": "x.qcow2", "checksum": "00"}, "steps": [{"name": "long"}], "surprise": "<script>",
}


def made(**changes):
    return record(copy.deepcopy(GOOD) | changes, VERSION, "https://example.com/1", NOW)


class Tests(unittest.TestCase):
    def test_it_keeps_only_what_it_knows(self):
        saved = made()
        self.assertEqual(saved["outcome"], "pass")
        self.assertNotIn("surprise", saved)
        self.assertNotIn("steps", saved)

    def test_a_pass_needs_the_leftovers_check(self):
        for verdict in ("failure", "skipped", None):
            saved = made(second_check=verdict)
            self.assertEqual((saved["outcome"], saved["outage"]["kind"]), ("outage", "machine"))

    def test_results_that_make_no_sense_are_refused(self):
        old = (NOW - timedelta(days=2)).isoformat()
        for changes in (
            {"guide": "../runner"}, {"guide": "works"}, {"guide": None}, {"system": "windows"}, {"outcome": "great"},
            {"version": {**VERSION, "guide.md": "z"}}, {"version": None}, {"started": old}, {"started": "2026-12-26T11:00:00"},
            {"finished": None}, {"outcome": "fail"}, {"outcome": "outage"}, {"outcome": "outage", "outage": {"kind": "new"}},
            {"outcome": "fail", "failure": {"step": ["a"]}},
        ):
            with self.assertRaises(Refused, msg=str(changes)):
                made(**changes)

    def test_a_long_error_is_cut(self):
        failure = {"step": "Install", "problem": "it ended with error code 1", "output": "x" * 400 + "\n" + "y\n" * 9000, "line": 12}
        saved = made(outcome="fail", failure=failure)["failure"]
        self.assertLess(len(saved["output"]), 2100)
        self.assertEqual((saved["step"], saved["line"], saved["after_restart"]), ("Install", 12, False))

    def test_it_tries_again_only_when_that_can_help(self):
        for answers, calls, works in (([409, 0, 201], 3, True), ([403], 1, False), ([422], 1, False), ([409] * 6, 6, False)):
            with mock.patch.object(save, "call", side_effect=[(code, "") for code in answers]) as call:
                if works:
                    put("a/b", "t", "p", made(), wait=lambda _: None)
                else:
                    with self.assertRaises(Refused):
                        put("a/b", "t", "p", made(), wait=lambda _: None)
            self.assertEqual(call.call_count, calls)


if __name__ == "__main__":
    unittest.main()
