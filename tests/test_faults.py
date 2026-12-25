"""Tests for the planted faults. They run anywhere, without a virtual machine."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runner"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from faults import FAULTS, GUIDE, plant
from guide import load


class FaultTests(unittest.TestCase):
    def test_each_fault_leaves_a_guide_that_only_a_run_can_catch(self):
        for name, fault in FAULTS.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                copy = plant(name, folder)
                _, steps, _, checks, problems = load(copy)
                self.assertEqual(problems, [])
                self.assertIn(fault.step, [s.name for s in steps])
                if fault.check:
                    self.assertIn((fault.step, fault.check), [(c.step, c.name) for c in checks])
                self.assertNotEqual((copy / "guide.md").read_bytes(), (GUIDE / "guide.md").read_bytes())
                self.assertEqual((copy / "checks.toml").read_bytes(), (GUIDE / "checks.toml").read_bytes())

    def test_nothing_gives_the_fault_away(self):
        for name in FAULTS:
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                copy = plant(name, folder)
                self.assertEqual(copy.name, "web-server")
                self.assertEqual(sorted(path.name for path in copy.iterdir()), ["checks.toml", "guide.md"])
                text = "".join(path.read_text(encoding="utf-8").lower() for path in copy.iterdir())
                for word in ("fault", "broken", "on purpose", "missing", name):
                    self.assertNotIn(word, text)
                if name == "missing-step":
                    self.assertNotIn("let visitors in", text)


if __name__ == "__main__":
    unittest.main()
