import sys
import unittest
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "runner"))

from machine import Machine, MachineError, published_sum, scrub, user_data
from trial import passed, table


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
        self.assertEqual(scrub("host 2001:db8::5: refused"), "host [address]: refused")
        for text in ("from fe80::1:", "addr:fe80::1", "IPv6:2001:db8::5", "x=2001:db8::5,"):
            self.assertIn("[address]", scrub(text))
            self.assertNotIn("::", scrub(text))
        self.assertEqual(scrub("ip-10-1-0-4.ec2.internal up"), "[host] up")
        with mock.patch("socket.gethostname", return_value="runner1abc"):
            self.assertEqual(scrub("on RUNNER1ABC.example.net now"), "on [host] now")
        for text in ("at 12:34:56 today", "version 6.12.57", "std::string"):
            self.assertEqual(scrub(text), text)

    def test_user_data_indents_the_key(self):
        text = user_data("ssh-ed25519 A x\n", "BEGIN\nabc\nEND\n", "ssh-ed25519 B y\n")
        self.assertIn("  ed25519_private: |\n    BEGIN\n    abc\n    END\n  ed25519_public: ssh-ed25519 B y\n", text)

    def test_service_log_leaves_out_what_came_before_the_last_start_or_reload(self):
        def said(log):
            machine = SimpleNamespace(run=lambda command: SimpleNamespace(stdout=log + "\n"))
            return Machine.service_log(machine, "a.service")

        started = "Starting a.service - A...\nold news\nStarted a.service - A.\n"
        failed = "Reloading a.service - A...\nError: no such word\nReload failed for a.service - A."
        self.assertEqual(said(started + failed), failed)
        self.assertEqual(said("old news\n" + started.strip()), started.strip())
        self.assertEqual(said("Starting the engine\nError: no such word"), "Starting the engine\nError: no such word")
        self.assertEqual(said(""), "")

    def test_table_never_shows_a_failed_run_as_a_pass(self):
        row = {"system": "debian-13", "cloud": "AWS", "download": 1, "login": None, "setup": None, "restart": None,
               "deleted": True, "left": [], "second_check": "success", "ok": False, "error": "no\n\nlogin|x"}
        self.assertIn("| no | no | no | yes | nothing | FAIL: no login\\|x |", table([row]))
        row.update(ok=True, error=None)
        self.assertTrue(passed(row))
        for verdict in ("failure", "cancelled", "skipped", None):
            row["second_check"] = verdict
            self.assertFalse(passed(row))
            self.assertIn("FAIL: the second leftovers check said", table([row]))


if __name__ == "__main__":
    unittest.main()
