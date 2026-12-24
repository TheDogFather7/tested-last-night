import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "runner"))

from machine import MachineError, published_sum, scrub, user_data
from trial import table


class Tests(unittest.TestCase):
    def test_checksum_formats(self):
        sums = "AA11  other.img\nbb22 *ubuntu.img\ncc33  debian.qcow2\n"
        self.assertEqual(published_sum(sums, "ubuntu.img"), "bb22")
        self.assertEqual(published_sum(sums, "debian.qcow2"), "cc33")
        with self.assertRaises(MachineError):
            published_sum(sums, "missing.img")

    def test_scrub_hides_addresses_and_keeps_the_rest(self):
        self.assertEqual(scrub("inet 203.0.113.7/24 up"), "inet [address]/24 up")
        self.assertEqual(scrub("inet6 fe80::1:2/64"), "inet6 [address]/64")
        self.assertEqual(scrub("server 203.0.113.7."), "server [address].")
        self.assertEqual(scrub("203.0.113.7:443"), "[address]:443")
        for text in ("at 12:34:56 today", "version 6.12.57", "std::string"):
            self.assertEqual(scrub(text), text)

    def test_user_data_indents_the_key(self):
        text = user_data("ssh-ed25519 A x\n", "BEGIN\nabc\nEND\n", "ssh-ed25519 B y\n")
        self.assertIn("  ed25519_private: |\n    BEGIN\n    abc\n    END\n  ed25519_public: ssh-ed25519 B y\n", text)

    def test_table_never_shows_a_failed_run_as_a_pass(self):
        row = {"system": "debian-13", "cloud": "AWS", "download": 1, "login": None, "setup": None, "restart": None,
               "deleted": True, "left": [], "ok": False, "error": "no login"}
        self.assertIn("| no | no | no | yes | nothing | FAIL: no login |", table([row]))


if __name__ == "__main__":
    unittest.main()
