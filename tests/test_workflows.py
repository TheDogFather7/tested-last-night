"""Reads the workflow files as text, because Python has no YAML of its own. So they keep to one way of writing."""

import json
import re
import unittest
from pathlib import Path

GITHUB = Path(__file__).resolve().parent.parent / ".github"
FILES = sorted((GITHUB / "workflows").iterdir())

# Everything a job may write. Any other job can only read
MAY_WRITE = {
    ("test-guide.yml", "save"): {"contents"},
    ("try-locks.yml", "bot"): {"contents", "pull-requests"},
}
MACHINE = re.compile(r"runner/run\.py test|runner/trial\.py run|runner/locks\.py machine|on_machine\.py|qemu", re.I)


def without_comments(text):
    return re.sub(r"(?m)(^|\s)#.*$", r"\1", text)


def jobs(text):
    """Each job's name and its lines."""
    parts = re.split(r"(?m)^  ([\w-]+):[ ]*$", text.split("\njobs:\n", 1)[1])
    return dict(zip(parts[1::2], parts[2::2]))


def permissions(job):
    found = re.search(r"(?m)^    permissions:[ ]*\n((?:      .*\n)+)", job)
    return dict(re.findall(r"(?m)^      ([\w-]+): (\w+)[ ]*$", found[1])) if found else None


def scripts(text):
    """The script of every step. A list of runs that happens to be called `run` isn't one."""
    found = re.findall(r"(?m)^( +)(?:- )?run: (.*(?:\n(?:\1 +.*|[ ]*(?=\n)))*)", text)
    return [script for _, script in found if not script.startswith("${{ fromJSON(")]


class Tests(unittest.TestCase):
    def setUp(self):
        self.files = {file.name: without_comments(file.read_text(encoding="utf-8")) for file in FILES}

    def test_a_workflow_starts_with_no_access(self):
        for name, text in self.files.items():
            self.assertRegex(text, r"(?m)^permissions: \{\}$", name)
            self.assertEqual(len(re.findall(r"permissions", text)), 1 + len(jobs(text)), name)

    def test_each_job_can_only_write_what_it_has_to(self):
        for name, text in self.files.items():
            for job, lines in jobs(text).items():
                access = permissions(lines)
                self.assertTrue(access, f"{name}, {job}")
                self.assertLessEqual(set(access.values()), {"read", "write"}, f"{name}, {job}")
                writes = {what for what, how in access.items() if how == "write"}
                self.assertEqual(writes, MAY_WRITE.get((name, job), set()), f"{name}, {job}")

    def test_a_job_that_starts_a_test_machine_only_reads(self):
        started = 0
        for name, text in self.files.items():
            for job, lines in jobs(text).items():
                if MACHINE.search(lines):
                    started += 1
                    self.assertEqual(permissions(lines), {"contents": "read"}, f"{name}, {job}")
                    self.assertNotRegex(lines, r"(?m)^    environment:", f"{name}, {job}")
                    looks = re.search(r"runner/locks\.py (job|keys)", lines)
                    self.assertTrue(looks and looks.start() < lines.index("Install QEMU"), f"{name}, {job}: it has to look for keys first")
        self.assertGreaterEqual(started, 3)

    def test_no_workflow_uses_a_secret(self):
        for name, text in self.files.items():
            self.assertNotRegex(text, r"(?i)\bsecrets\b", name)

    def test_strangers_cannot_start_a_workflow_that_has_access(self):
        for name, text in self.files.items():
            self.assertNotRegex(text, r"pull_request|workflow_run|issue|discussion|repository_dispatch", name)

    def test_no_login_stays_behind_and_actions_are_pinned(self):
        for name, text in self.files.items():
            uses = re.findall(r"uses: (\S+)", text)
            for action in uses:
                self.assertRegex(action, r"^actions/[\w-]+@[0-9a-f]{40}$", name)
            self.assertEqual(sum("checkout@" in u for u in uses), text.count("persist-credentials: false"), name)

    def test_input_never_becomes_part_of_a_script(self):
        for name, text in self.files.items():
            for script in scripts(text):
                self.assertNotIn("${{", script, name)
        blank = "      - name: a\n        run: |\n          one\n\n          two ${{ inputs.x }}\n      - name: b\n"
        self.assertIn("${{", scripts(blank)[0])

    def test_the_owner_reviews_every_file(self):
        lines = [line for line in (GITHUB / "CODEOWNERS").read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(lines, ["* @TheDogFather7"])
        review = json.loads((GITHUB / "rulesets" / "2-review.json").read_text())["rules"][0]["parameters"]
        self.assertTrue(review["require_code_owner_review"] and review["required_approving_review_count"])


if __name__ == "__main__":
    unittest.main()
