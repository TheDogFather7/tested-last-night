"""Tests for telling a network failure from a broken guide."""

import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runner"))

import network
from network import DOWN, NO_NAME, REFUSED, WORKS, Sign, judge, signs

KEY = "curl -fsSL -o /tmp/caddy.key https://dl.cloudsmith.io/public/caddy/stable/gpg.key"
INDEX = "https://dl.cloudsmith.io/public/caddy/stable/deb/debian/dists/any-version/InRelease"


class SignTests(unittest.TestCase):
    def one(self, command, output, **more):
        found = signs(command, output, **more)
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_curl(self):
        for said in (
            "curl: (6) Could not resolve host: dl.cloudsmith.io",
            "curl: (7) Failed to connect to dl.cloudsmith.io port 443 after 12 ms: Could not connect to server",
            "curl: (28) Connection timed out after 300000 milliseconds",
            "curl: (35) Recv failure: Connection reset by peer",
            "curl: (56) Recv failure: Connection reset by peer",
        ):
            with self.subTest(said):
                sign = self.one(KEY, said)
                self.assertEqual((sign.urls, sign.busy), ([KEY.split()[-1]], False))
        moved = self.one(KEY, "curl: (7) Failed to connect to cdn.example.com port 8443 after 1 ms: Could not connect to server")
        self.assertEqual(moved.urls, ["http://cdn.example.com:8443/"])

    def test_a_server_that_wont_help(self):
        for code in (402, 403, 429, 500, 503):
            self.assertTrue(self.one(KEY, f"curl: (22) The requested URL returned error: {code}").busy)
            self.assertTrue(self.one("sudo apt update", f"Error: Failed to fetch {INDEX}  {code}  Whatever [IP: 192.0.2.7 443]").busy)
        self.assertTrue(self.one("wget https://example.com/x", "2026-12-24 10:00:00 ERROR 503: Service Unavailable.").busy)
        mirror = f"E: Failed to fetch {INDEX}  File has unexpected size (5 != 6). Mirror sync in progress? [IP: 192.0.2.7 443]"
        self.assertTrue(self.one("sudo apt update", mirror).busy)

    def test_apt(self):
        for said in (
            "Could not connect to dl.cloudsmith.io:443 (192.0.2.7). - connect (111: Connection refused)",
            "Temporary failure resolving 'dl.cloudsmith.io'",
            "Could not resolve 'dl.cloudsmith.io'",
            "Connection timed out [IP: 192.0.2.7 443]",
        ):
            for start in ("W", "E", "Warning", "Error"):
                with self.subTest(said):
                    sign = self.one("sudo apt update", f"{start}: Failed to fetch {INDEX}  {said}")
                    self.assertEqual((sign.urls, sign.busy), ([INDEX], False))

    def test_a_broken_guide_has_no_signs(self):
        for command, output in (
            (KEY, "curl: (22) The requested URL returned error: 404"),
            (KEY, "curl: (56) The requested URL returned error: 404"),
            (KEY, "curl: (23) Failure writing output to destination"),
            (KEY, "curl: (3) URL rejected: Malformed input to a URL function"),
            ("sudo apt update", f"E: Failed to fetch {INDEX}  404  Not Found [IP: 192.0.2.7 443]"),
            ("sudo apt install cady", "E: Unable to locate package cady"),
            ("sudo apt update", "E: The repository 'https://example.com stable Release' does not have a Release file."),
            # The server's own page, not the internet's
            ("curl -fsS http://localhost/", "curl: (7) Failed to connect to localhost port 80 after 0 ms: Could not connect to server"),
            ("curl -fsS http://127.0.0.1:8080/", "curl: (7) Failed to connect to 127.0.0.1 port 8080 after 0 ms: Could not connect to server"),
            ("curl -fsS http://10.0.2.15/", "curl: (28) Connection timed out after 5000 milliseconds"),
            ("curl -fsS http://localhost/", "curl: (22) The requested URL returned error: 502"),
            ("curl -fsS http://localhost/", "curl: (52) Empty reply from server"),
        ):
            with self.subTest(output):
                self.assertEqual(signs(command, output), [])

    def test_debians_list_of_mirrors(self):
        # The last message only names a file on the server, so the address comes from the lines above it
        start = "Err:3 https://deb.debian.org/debian trixie InRelease\n  503  Service Unavailable\n"
        name = "Error: Failed to fetch mirror+file:/etc/apt/mirrors/debian.list/dists/trixie/InRelease  "
        for said, busy in (("503  Service Unavailable [IP: 192.0.2.7 443]", True), ("Connection timed out [IP: 192.0.2.7 443]", False)):
            sign = self.one("sudo apt update", start + name + said)
            self.assertEqual((sign.urls, sign.busy), (["https://deb.debian.org/debian"], busy))

    def test_an_old_mirror(self):
        said = f"E: Release file for {INDEX} is expired (invalid since 1d 2h). Updates for this repository will not be applied."
        self.assertTrue(self.one("sudo apt update", said).busy)

    def test_a_command_that_worked_only_counts_for_what_apt_missed(self):
        wget = "Connecting to example.com (example.com)|2001:db8::1|:443... failed: Network is unreachable."
        self.assertEqual(len(signs("wget https://example.com/x", wget)), 1)
        self.assertEqual(signs("wget https://example.com/x", wget, worked=True), [])
        self.assertEqual(signs("wget https://example.com/x", wget + "\nConnecting to example.com (example.com)|192.0.2.7|:443... connected.\nERROR 404: Not Found."), [])
        self.one("sudo apt update", f"W: Failed to fetch {INDEX}  Temporary failure resolving 'dl.cloudsmith.io'", worked=True)

    def test_trouble_with_the_servers_own_page_needs_proof(self):
        for command in (
            "curl -fsS -H 'Origin: https://example.com' http://localhost/",
            "curl -fsS --resolve example.com:443:127.0.0.1 https://example.com/",
        ):
            for said in ("curl: (52) Empty reply from server", "curl: (22) The requested URL returned error: 502"):
                self.assertTrue(self.one(command, said).proof)
        self.assertFalse(self.one(KEY, "curl: (52) Empty reply from server").proof)

    def test_a_download_that_fails_without_a_word(self):
        self.assertTrue(self.one("wget -qO /tmp/x https://example.com/x", "").proof)
        self.assertEqual(signs("wget -qO /tmp/x https://example.com/x", "", worked=True), [])

    def test_a_slow_download(self):
        output = "Get:1 https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version/main amd64 caddy amd64 2.11 [16.0 MB]\n" \
                 "12% [1 caddy 2000 kB/16.0 MB 12%]      2048 B/s 1h 55min 3s"
        self.assertTrue(self.one("sudo apt install caddy", output, stuck=True).busy)

    def test_a_command_that_never_finished(self):
        self.assertTrue(self.one(KEY, "", stuck=True).proof)
        sign = self.one("sudo apt update", "Hit:1 x\n0% [Connecting to deb.debian.org (192.0.2.7)]", stuck=True)
        self.assertEqual(sign.urls, ["https://deb.debian.org/"])
        self.assertEqual(signs("sudo ufw enable", "Proceed with operation (y|n)?", stuck=True), [])


class JudgeTests(unittest.TestCase):
    def outage(self, sign, here, inside=None):
        with mock.patch.object(network, "from_here", return_value=here), \
                mock.patch.object(network, "from_inside", return_value=inside) as asked:
            judged = judge([sign], None)[0]
            self.assertEqual(asked.called, here == WORKS)
        return judged["outage"]

    def test_who_is_to_blame(self):
        sign = Sign("x", ["https://example.com/"])
        self.assertTrue(self.outage(sign, DOWN))
        self.assertFalse(self.outage(sign, NO_NAME))
        self.assertFalse(self.outage(sign, WORKS, DOWN))
        self.assertFalse(self.outage(sign, WORKS, NO_NAME))
        self.assertTrue(self.outage(sign, WORKS, WORKS))
        self.assertTrue(self.outage(sign, REFUSED))
        self.assertTrue(self.outage(sign, WORKS, REFUSED))

    def test_some_signs_need_proof(self):
        for busy in (False, True):
            sign = Sign("x", ["https://example.com/"], proof=True, busy=busy)
            self.assertTrue(self.outage(sign, DOWN))
            self.assertFalse(self.outage(sign, WORKS, WORKS))
            self.assertFalse(self.outage(sign, WORKS, DOWN))

    def test_a_refusal_needs_no_second_look(self):
        with mock.patch.object(network, "from_here", side_effect=AssertionError):
            self.assertTrue(judge([Sign("x", ["https://example.com/"], busy=True)], None)[0]["outage"])

    def test_each_server_is_tried_once(self):
        with mock.patch.object(network, "from_here", return_value=DOWN) as here:
            judge([Sign("x", [f"https://example.com/{n}"]) for n in range(30)], None)
        self.assertEqual(here.call_count, 1)


class ProbeTests(unittest.TestCase):
    """These use a small web server on this computer, so they do without the fence."""

    def setUp(self):
        unfenced = mock.patch.object(network, "FENCED", [sys.executable])
        unfenced.start()
        self.addCleanup(unfenced.stop)

    def test_what_a_probe_says(self):
        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(int(self.path[1:]))
                self.end_headers()

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        base = f"http://127.0.0.1:{server.server_port}/"
        self.assertEqual([network.from_here(base + code) for code in ("200", "404", "503")], [WORKS, WORKS, REFUSED])
        server.shutdown()
        server.server_close()
        self.assertEqual(network.from_here(base + "200"), DOWN)

    def test_a_name_that_doesnt_exist(self):
        self.assertEqual(network.reading("no such name"), NO_NAME)
        self.assertEqual(network.reading(""), DOWN)

    def test_inside(self):
        machine = SimpleNamespace(run=mock.Mock(return_value=SimpleNamespace(stdout="answered 200\n")))
        self.assertEqual(network.from_inside(machine, "https://example.com/"), WORKS)
        machine.run.side_effect = subprocess.TimeoutExpired("x", 60)
        self.assertEqual(network.from_inside(machine, "https://example.com/"), DOWN)


if __name__ == "__main__":
    unittest.main()
