import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "runner"))

from locks import GITHUBS_OWN, KEYS, Locks, check_finds, fake_key, fingerprint, key_body, missing_from, read_finds, refused, search_command
from machine import MachineError, fence_rules

BODY = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW"
PRIVATE = f"-----BEGIN OPENSSH {'PRIVATE'} KEY-----\n{BODY}\nQyNTUxOQ==\n-----END OPENSSH {'PRIVATE'} KEY-----\n"


class Fence(unittest.TestCase):
    def test_names_work_and_the_rest_of_this_computer_does_not(self):
        rules = [" ".join(rule) for rule in fence_rules("# comment\nnameserver 127.0.0.53\noptions edns0\nsearch lan\n")]
        names, lo = rules.index("-d 127.0.0.53/32 -p udp --dport 53 -j ACCEPT"), rules.index("-o lo -j REJECT")
        self.assertLess(names, lo)
        self.assertEqual(sum("ACCEPT" in rule for rule in rules), 3)
        for net in ("169.254.0.0/16", "168.63.129.16/32", "10.0.0.0/8"):
            self.assertIn(f"-d {net} -j REJECT", rules)

    def test_only_answers_get_through_not_every_known_connection(self):
        self.assertEqual(" ".join(fence_rules("")[0]), "-m conntrack --ctstate ESTABLISHED --ctdir REPLY -j ACCEPT")


@unittest.skipUnless(sys.platform == "linux", "it reads /proc")
class Search(unittest.TestCase):
    def search(self, files, **env):
        with tempfile.TemporaryDirectory() as folder:
            for name, text in files.items():
                (Path(folder) / name).write_text(text)
            done = subprocess.run(search_command([folder]), capture_output=True, text=True, env={**os.environ, **env})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(BODY, done.stdout)
        return read_finds(done.stdout)

    def test_it_finds_keys_in_files_and_never_prints_them(self):
        key = fake_key()
        finds = self.search({
            "a": f"x={key}\n", "b": PRIVATE, "c": json.dumps(PRIVATE), "d": "sk-" + "ant-abc123", "e": "nothing here",
            "f": f"the first line is -----BEGIN {'PRIVATE'} KEY----- and that's all",
        })
        found = {(Path(where).name, kind): value for where, kind, value in finds if where.startswith("/")}
        self.assertEqual(set(found), {("a", "a GitHub key"), ("b", "a private key"), ("c", "a private key"), ("d", "a Claude key")})
        self.assertEqual(found["a", "a GitHub key"], fingerprint(key))
        self.assertEqual({found["b", "a private key"], found["c", "a private key"]}, {fingerprint(key_body(PRIVATE))})

    def test_it_finds_variables_by_name_and_by_value(self):
        key = fake_key()
        finds = self.search({}, PLAIN=key, MY_PASSWORD="hunter2", EMPTY_TOKEN="")
        self.assertIn(("the variable PLAIN of python3", "a GitHub key", fingerprint(key)), [(w, k, v) for w, k, v in finds])
        self.assertTrue(any("MY_PASSWORD" in where for where, _, _ in finds))
        self.assertFalse(any("EMPTY_TOKEN" in where for where, _, _ in finds))

    def test_a_github_key_with_a_signed_token_inside_is_one_key(self):
        signed = "eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + ".c"
        finds = self.search({"a": "ghs" + "_" + "1" * 20 + signed, "b": signed})
        found = sorted((Path(where).name, kind) for where, kind, _ in finds if where.startswith("/"))
        self.assertEqual(found, [("a", "a GitHub key"), ("b", "a signed token")])


class Verdicts(unittest.TestCase):
    def test_a_search_that_stops_early_is_not_a_clean_one(self):
        self.assertEqual(read_finds('"searched everything"\n'), [])
        for output in ("", '["/a", "a GitHub key", "00"]\n'):
            with self.assertRaises(MachineError):
                read_finds(output)

    def test_the_planted_key_has_to_be_found_and_nothing_else(self):
        def opened(finds):
            locks = Locks()
            check_finds(locks, finds, {"planted.txt": "p"}, {"known"}, "here")
            return len(locks.open)

        planted = ("/tmp/planted.txt", "a GitHub key", "p")
        self.assertEqual(opened([planted, ("/etc/x", "a private key", "known")]), 0)
        self.assertEqual(opened([]), 1)
        self.assertEqual(opened([("/tmp/planted.txt", "a GitHub key", "other")]), 2)
        self.assertEqual(opened([planted, ("/root/x", "a GitHub key", "other")]), 1)

    def test_only_githubs_own_files_are_let_through(self):
        for path in ("/etc/ssh/ssh_host_rsa_key", "/home/runner/actions-runner/cached/.credentials"):
            self.assertTrue(GITHUBS_OWN.fullmatch(path))
        for path in ("/home/runner/.credentials", "/home/runner/work/_temp/x", "/etc/ssh/other_key", "/home/runner/actions-runner/a/b"):
            self.assertFalse(GITHUBS_OWN.fullmatch(path))

    def test_only_a_missing_permission_counts_as_refused(self):
        self.assertTrue(refused(403, '{"message":"Resource not accessible by integration"}'))
        for code, text in ((403, "API rate limit exceeded"), (422, "Reference does not exist"), (404, "Not Found"), (201, "{}"), (0, "timed out")):
            self.assertFalse(refused(code, text))

    def test_a_rule_that_is_off_or_weaker_is_noticed(self):
        wanted = {"name": "a", "target": "branch", "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                  "rules": [{"type": "deletion"}, {"type": "pull_request", "parameters": {"required_approving_review_count": 1}}]}
        live = json.loads(json.dumps(wanted)) | {"enforcement": "active"}
        self.assertEqual(missing_from(live, wanted), [])
        self.assertTrue(missing_from(live | {"enforcement": "disabled"}, wanted))
        self.assertTrue(missing_from(live | {"rules": live["rules"][:1]}, wanted))
        self.assertTrue(missing_from(live | {"conditions": {"ref_name": {"include": [], "exclude": []}}}, wanted))
        live["rules"][1]["parameters"]["required_approving_review_count"] = 0
        self.assertTrue(missing_from(live, wanted))

    def test_the_kinds_of_key_do_not_match_ordinary_text(self):
        import re

        for text in ("ghs_short", "github_pattern", "sk-antenna", "eyJust.a.word", "the PRIVATE KEY----- line"):
            self.assertFalse([kind for kind, look in KEYS.items() if re.search(look, text)], text)


if __name__ == "__main__":
    unittest.main()
