"""Tests for the guide format. They run anywhere, without a virtual machine."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runner"))

from guide import TITLES, Prompt, command_problem, compare, load, main, read_checks, read_guide
from machine import SYSTEMS

GUIDE = """# Say hello

Some words about it.

## Before you start

- A server

## Steps

### Get the tools

**Debian 13 only.**

Words with `<code>` in them.

```bash
sudo apt install hello
```

If it asks `Continue? [Y/n]`, answer `y`.

### Say it

```bash
sudo tee /etc/hello <<'EOF'
# not a heading
hello

there
EOF
```

It prints this:

```text
hello
```

```bash
hello --file \\
  /etc/hello
```

When it asks `Loud?`, answer `no`.
When it asks `Where?`, press Enter.

## Say it in French (not tested)

```bash
hello --french
```
"""

CHECKS = """
[required_steps]
"debian-13" = ["Get the tools", "Say it"]
"ubuntu-26.04" = ["Say it"]

[[check]]
step = "Say it"
name = "It says hello"
run = "hello"
shows = "hello"

[[check]]
step = "Say it"
name = "The page says hello"
visit = "http://server/"
shows = "hello"
after_restart = true

[[check]]
step = "Say it"
name = "Other ports are blocked"
blocked_port = 8080
"""


class Guide(unittest.TestCase):
    def finds(self, message, text):
        problems = read_guide(text)[2]
        self.assertTrue(any(message in p for p in problems), f"{message!r} not in {problems}")

    def change(self, old, new, message):
        self.assertEqual(GUIDE.count(old), 1, old)
        self.finds(message, GUIDE.replace(old, new))

    def test_systems_match_the_machines(self):
        self.assertEqual(TITLES.keys(), SYSTEMS.keys())

    def test_reads_a_good_guide(self):
        title, steps, problems = read_guide(GUIDE)
        self.assertEqual(problems, [])
        self.assertEqual(title, "Say hello")
        self.assertEqual([s.name for s in steps], ["Get the tools", "Say it"])
        self.assertEqual(steps[0].systems, ("debian-13",))
        self.assertEqual(steps[1].systems, ("debian-13", "ubuntu-26.04"))
        self.assertEqual(steps[0].commands[0].prompts, [Prompt("Continue? [Y/n]", "y", False)])
        write, say = steps[1].commands
        self.assertEqual(write.text, "sudo tee /etc/hello <<'EOF'\n# not a heading\nhello\n\nthere\nEOF")
        self.assertEqual(write.prompts, [])
        self.assertEqual(say.prompts, [Prompt("Loud?", "no", True), Prompt("Where?", "", True)])
        self.assertEqual(GUIDE.splitlines()[say.line - 1], say.text.splitlines()[0])

    def test_every_step_needs_a_name_and_a_command(self):
        self.change("### Say it", "###", "this step has no name")
        self.change("### Say it", "### Say nothing\n\n### Say it", 'the step "Say nothing" has no command')
        self.change("### Say it", "### Get the tools", "another step is already called")
        self.change("sudo apt install hello", "# only a comment", "no command in it")

    def test_every_guide_needs_a_title_and_steps(self):
        self.change("# Say hello\n", "", "there's no title")
        self.change("## Steps", "## Step", 'there\'s no "## Steps" section')
        self.finds("there are no steps", "# Title\n\n## Steps\n")
        self.finds("one title", GUIDE + "\n# Again\n")
        self.finds('one "## Steps"', GUIDE + "\n## Steps\n")

    def test_a_command_never_goes_missing_quietly(self):
        self.change("```bash\nsudo apt", "```sh\nsudo apt", "not sh")
        self.change("```bash\nsudo apt", "```\nsudo apt", "not nothing")
        self.change("```bash\nsudo apt", "  ```bash\nsudo apt", "beginning of the line")
        self.change("Some words about it.", "```bash\nhello\n```", "nothing here gets tested")
        self.change(" (not tested)", "", "nothing here gets tested")
        self.change("It prints this:", "    hello again", "never runs")
        self.change("It prints this:", "\thello again", "never runs")
        self.change("- A server", "Run this:\n\n    hello", "never runs")
        self.assertEqual(read_guide(GUIDE.replace("- A server", "- A server\n    with a name"))[2], [])
        self.change("It prints this:", "> ```bash", "can't sit inside")
        self.change("## Steps\n", "## Steps\n\n```bash\nhello\n```\n", "before the first step")
        self.finds("never ends", GUIDE.rstrip()[:-3])

    def test_nothing_is_hidden_from_readers(self):
        self.change("It prints this:", "<!-- hello -->", "no HTML")
        self.change("It prints this:", "[//]: # (hello)", "don't show on the page")
        self.change("It prints this:", "<details>", "no HTML")
        self.change("It prints this:", "Go to <your-server>.", "no HTML")
        self.change("Some words about it.", "Words\n---", "no underlined headings")

    def test_one_command_in_each_block(self):
        self.change("sudo apt install hello", "sudo apt update\nsudo apt install hello", "a block of its own")
        self.change("  /etc/hello", "\t/etc/hello", "use spaces, not tabs")
        self.change("\nEOF\n", "\n", "should end with EOF never does")
        for text in (
            "a", "a \\\n  b", "a &&\nb", "a |\nb", "# don't\n\na", "a <<E\nb; c || d\nit's\nE", 'a <<-"E"\nb\nE', "a <<< b",
            "a <<E1 && b <<E2\n1\nE1\n2\nE2", "a <<\\E\nb\nE", "a <<E-F\nb\nE-F", "a 'b; c' 2>&1", "a && b", "a 'x?y&z'",
            "a &> b", "(a && b)", "a |& b", "sudo -u b c -i", "bash a.sh", "sudo sh a.sh", "su b -c 'd e'",
            "a  # it's fine; really & truly", "a -exec b {} \\;", "a ';' b", "a 'b' \"c; d\" # e", "a#b", "a \\\n  -b # c",
            "a && sudo -u b-c d", "docker run -d a", "docker compose up -d", "a | grep b", "a | sudo sh", "sudo bash a.sh",
            "a | sudo tee b <<'E'\nc; d\nE", "sudo -u b psql -c 'c;'", "curl -fLo a b", "sudo install -m 0755 -d a", "sudo -k",
            "sudo -u a curl --fail --location b", "curl --fail-with-body -L a", "curl -sSLf a > b", "curl -f http://localhost/",
            "sudo apt install curl", "apt install curl a", "wget a",
        ):
            self.assertIsNone(command_problem(text), text)
        for text, message in {
            "a\nb": "own", "a \\ \n  b": "own", "a <<E\nb\nE\nc": "own", "": "no command", "a <<'E'\nb\n E": "end with E",
            "a &&": "partway", "a \\": "partway", "a |": "partway", "a 'b": "quote", "a; b": "hide", "a || true": "hide",
            "a &": "hide", "a x?y&z": "hide",
            "(a); b": "hide", "(a)||b": "hide", "(a)& b": "hide", "a $(b);c": "hide",
            "exec a": "another shell", "newgrp a": "another shell", "sudo su - a": "another shell",
            "sudo -iu a": "another shell", "sudo -s": "another shell", "bash": "another shell",
            "sudo -i  # b": "another shell", "a && newgrp b": "another shell", "sudo -u a-b bash": "another shell",
            "sudo -E bash -l": "another shell", "sudo --login": "another shell", "A=b bash": "another shell",
            "sudo docker exec -it a sh": "another shell", "docker run -it a:1 bash": "another shell",
            "curl a | sudo sh": "failed download", "sudo curl -fsSL a | sudo gpg -o b": "failed download",
            "sudo -u a psql <<'E'\nb;\nE": "unnoticed", "a <<E | sudo sh\nb\nE": "unnoticed",
            "a # b' c'\nd": "own", 'a "b': "quote",
            "curl -o a b": "needs -f", "sudo curl -sSL a": "needs -f", "a && curl b": "needs -f", "curl --fail-early a": "needs -f",
            "A=b sudo -u c curl d": "needs -f", "curl -o --file a": "needs -f", "curl -sofile a": "needs -f",
            "curl -fo a b": "needs -L", "curl -f a > b": "needs -L", "curl --fail --output L a": "needs -L",
        }.items():
            self.assertIn(message, command_problem(text) or "", text)

    def test_prompts(self):
        self.change("When it asks `Loud?`, answer `no`.", "It asks `Loud?`. Say no.", "write a prompt")
        self.change("When it asks `Loud?`, answer `no`.", "- When it asks `Loud?`, answer `no`.", "write a prompt")
        for words in ("It'll ask how loud.", "When asked `Loud?`, type `no`.", "Answer `no` to `Loud?`.", "At the prompt, type `no`."):
            self.change("When it asks `Loud?`, answer `no`.", words, "write a prompt")
        self.change("### Say it\n", "### Say it\n\nWhen it asks `What?`, press Enter.\n", "below the command")

    def test_one_system_steps(self):
        self.change("**Debian 13 only.**", "**Debian 12 only.**", "a line in bold")
        self.change("**Debian 13 only.**", "**On your own computer.**", "a line in bold")
        self.change("**Debian 13 only.**", "**Debian 13 only.**\n\n**Ubuntu 26.04 only.**", "goes once, at the top")
        for words in ("**Debian 13 only**.", "*Debian 13 only.*", "Debian 13 only.", "**Debian 13 only.** Run this:", "Only on Debian 13."):
            self.change("**Debian 13 only.**", words, "exactly as")
        self.change("It prints this:", "**Debian 13 only.**", "goes once, at the top")

    def test_problems_name_the_right_line(self):
        problems = read_guide(GUIDE.replace("```bash\nsudo apt", "```sh\nsudo apt"))[2]
        line = GUIDE.splitlines().index("sudo apt install hello")
        self.assertIn(f"guide.md line {line}: mark this block", problems[0])
        self.assertIn('the step "Get the tools" has no command', problems[-1])


class Checks(unittest.TestCase):
    def change(self, old, new, message):
        self.assertEqual(CHECKS.count(old), 1, old)
        required, checks, problems = read_checks(CHECKS.replace(old, new))
        problems += compare(read_guide(GUIDE)[1], required, checks)
        self.assertTrue(any(message in p for p in problems), f"{message!r} not in {problems}")

    def test_reads_good_checks(self):
        required, checks, problems = read_checks(CHECKS)
        self.assertEqual(problems, [])
        self.assertEqual(required["ubuntu-26.04"], ["Say it"])
        self.assertEqual([c.after_restart for c in checks], [False, True, False])
        self.assertEqual(checks[2].blocked_port, 8080)
        self.assertEqual(compare(read_guide(GUIDE)[1], required, checks), [])

    def test_every_check_belongs_to_a_step(self):
        self.change('step = "Say it"\nname = "It says', 'step = "Say hi"\nname = "It says', 'belongs to the step "Say hi"')
        self.change('step = "Say it"\nname = "It says', 'step = "say it"\nname = "It says', 'belongs to the step "say it"')
        self.change('step = "Say it"\nname = "It says', 'name = "It says', "step is missing")

    def test_required_steps(self):
        self.change('"ubuntu-26.04" = ["Say it"]', '"ubuntu-26.04" = ["Say it", "Wave"]', 'requires the step "Wave"')
        self.change('"ubuntu-26.04" = ["Say it"]', '"ubuntu-26.04" = ["Get the tools"]', "but the guide skips it there")
        self.change('"ubuntu-26.04" = ["Say it"]', '"ubuntu-26.04" = ["Say it", "Say it"]', "listed twice")
        self.change('"ubuntu-26.04" = ["Say it"]', "", "needs a list of step names for ubuntu-26.04")
        self.change('"ubuntu-26.04"', "ubuntu-26.04", "unknown system")
        self.change("[required_steps]", "[required]", "isn't part of the format")

    def test_mistakes_in_a_check(self):
        self.change('run = "hello"', "", "exactly one of")
        self.change("blocked_port = 8080", 'blocked_port = 8080\nrun = "x"', "exactly one of")
        self.change("blocked_port = 8080", "blocked_port = 80800", "isn't a port")
        self.change("blocked_port = 8080", "blocked_port = true", "wrong kind")
        self.change("blocked_port = 8080", 'blocked_port = 8080\nshows = "x"', "nothing to show")
        self.change("after_restart = true", 'after_restart = "yes"', "wrong kind")
        self.change("after_restart = true", "after_reboot = true", "isn't part of the format")
        self.change("http://server/", "http://example.com/", "http://server/")
        self.change("http://server/", "http://[server/", "http://server/")
        self.change("http://server/", "http://server:99999/", "http://server/")
        self.change('run = "hello"', 'run = " "', "run is empty")
        self.change('name = "The page says hello"', 'name = "It says hello"', "same name")
        self.change('shows = "hello"\nafter', "after", "a wrong page would pass")
        self.change("[required_steps]", "[required_steps", "checks.toml: ")

    def test_no_checks_at_all(self):
        self.assertIn("there are no checks", read_checks("")[2][-1])
        self.assertIn("there are no checks", read_checks("check = 3")[2][-1])


class Folder(unittest.TestCase):
    def check(self, guide, checks):
        with tempfile.TemporaryDirectory() as folder:
            for name, text in (("guide.md", guide), ("checks.toml", checks)):
                if text is not None:
                    (Path(folder) / name).write_text(text, encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([folder])
            return code, out.getvalue()

    def test_a_good_guide_passes(self):
        code, out = self.check(GUIDE, CHECKS)
        self.assertEqual(code, 0, out)
        self.assertIn("Get the tools (1 command, Debian 13 only)", out)
        self.assertIn("check: The page says hello (after a restart)", out)

    def test_a_mark_at_the_start_of_the_file_is_fine(self):
        self.assertEqual(self.check("\ufeff" + GUIDE, "\ufeff" + CHECKS)[0], 0)

    def test_a_bad_guide_fails(self):
        self.assertEqual(self.check(GUIDE.replace("### Say it", "### Speak"), CHECKS)[0], 1)
        self.assertEqual(self.check(GUIDE, None)[0], 1)
        self.assertEqual(self.check(None, CHECKS)[0], 1)

    def test_an_added_step_is_a_note_not_a_problem(self):
        extra = GUIDE.replace("### Say it", "### Wait\n\n```bash\nsleep 1\n```\n\n### Say it")
        code, out = self.check(extra, CHECKS)
        self.assertEqual(code, 0, out)
        self.assertIn("note: not a required step on Debian 13", out)


class Published(unittest.TestCase):
    def test_every_guide_in_the_repo(self):
        folders = [p for p in (Path(__file__).resolve().parent.parent / "guides").glob("*") if p.is_dir()]
        self.assertTrue(folders)
        for folder in folders:
            self.assertEqual(load(folder)[4], [], folder.name)


if __name__ == "__main__":
    unittest.main()
