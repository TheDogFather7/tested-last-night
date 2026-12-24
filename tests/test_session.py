"""Tests for the login that follows a guide.

The ones that need a real bash in a real terminal run on Linux only.
"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runner"))

from guide import Prompt
from session import KEEP_LINES, Screen, Session, SessionError

LINUX = sys.platform == "linux"


def screen(*pieces):
    s = Screen("w0rd")
    for piece in pieces:
        s.feed(piece.encode() if isinstance(piece, str) else piece)
    return s


class ScreenTests(unittest.TestCase):
    def test_colours_and_titles_are_left_out(self):
        self.assertEqual(screen("\x1b]0;title\x07\x1b[1;31mred\x1b[0m\r\nnext\x1b(B").text(), "red\nnext")
        self.assertEqual(screen("\x1b]0;title\x1b\\a\x1bPstuff\x1b\\b").text(), "ab")

    def test_a_redrawn_line_shows_its_last_version(self):
        self.assertEqual(screen("0% [Working]\r            \rHit:1 one\r\n").text(), "Hit:1 one")
        self.assertEqual(screen("downloading 10%\rdone\x1b[K\r\n").text(), "done")
        self.assertEqual(screen("abc\b\bX").text(), "aXc")
        self.assertEqual(screen("abc\x1b[2K\x1b[Gx").text(), "x")

    def test_a_progress_bar_drawn_elsewhere_is_left_out(self):
        self.assertEqual(screen("one\r\n\x1b7\x1b[40;0f\x1b[42mProgress: [ 20%]\x1b[49m\x1b8two").text(), "one\ntwo")

    def test_codes_and_letters_can_arrive_in_pieces(self):
        whole = "\x1b]0;title\x07a\x1b[31mé\x1b[0m\r\n\x1b]7777;w0rd;done;3\x07z".encode()
        for size in (1, 2, 3, 5):
            s = screen(*[whole[i:i + size] for i in range(0, len(whole), size)])
            self.assertEqual((s.text(), s.status), ("aé\nz", 3))

    def test_broken_codes_dont_swallow_everything(self):
        self.assertIn("still here", screen("\x1b]" + "x" * 6000, "\r\nstill here").text())
        self.assertIn("still here", screen("\x1b[\x01still here").text())

    def test_only_its_own_marks_count(self):
        s = screen("\x1b]7777;other;done;0\x07")
        self.assertIsNone(s.status)
        s.begin()
        s.feed(b"$ the command\r\n\x1b]7777;w0rd;start\x07output\r\n\x1b]7777;w0rd;done;4\x07reader@blank:~$ ")
        self.assertEqual((s.phase, s.status, s.lines), ("done", 4, ["output"]))

    def test_a_command_nobody_typed_is_noticed(self):
        s = screen()
        s.begin()
        s.feed(b"\x1b]7777;w0rd;start\x07\x1b]7777;w0rd;done;0\x07$ y\r\n\x1b]7777;w0rd;start\x07")
        self.assertEqual((s.phase, s.status), ("stray", 0))

    def test_an_answered_question_isnt_asked_again(self):
        s = screen("Sure? [y/n] ")
        self.assertEqual(s.asking(), ("Sure? [y/n]", True))
        s.answered()
        self.assertEqual(s.asking()[0], "")
        s.feed(b"y\r\n")
        self.assertEqual(s.asking(), ("y", False))
        s.feed(b"\r\nReally? ")
        self.assertEqual(s.asking(), ("Really?", True))

    def test_a_long_output_loses_its_middle(self):
        s = screen("".join(f"line {n}\r\n" for n in range(3 * KEEP_LINES)))
        lines = s.text().splitlines()
        self.assertLess(len(lines), KEEP_LINES + 2)
        self.assertEqual((lines[0], lines[-1]), ("line 0", f"line {3 * KEEP_LINES - 1}"))
        self.assertIn(f"[{s.dropped} lines left out here]", lines)


@unittest.skipUnless(LINUX, "needs a Linux terminal")
class BashTests(unittest.TestCase):
    def setUp(self):
        # The limits are short, so a fault here can't hold everything up
        self.session = Session(["bash", "-i"])
        self.session.start()
        self.addCleanup(self.session.close)

    def run_it(self, command, *prompts, **limits):
        return self.session.run(command, prompts, **{"quiet": 15, "limit": 20, **limits})

    def good(self, command, *prompts, **limits):
        ran = self.run_it(command, *prompts, **limits)
        self.assertEqual((ran.problem, ran.exit), (None, 0), ran.output)
        return ran.output

    def test_output_and_exit_code(self):
        self.assertEqual(self.good("echo hello"), "hello")
        self.assertEqual(self.good("printf 'no line break'"), "no line break")
        ran = self.run_it("ls /nowhere")
        self.assertEqual(ran.exit, 2)
        self.assertIn("error code 2", ran.problem)
        self.assertIn("No such file", ran.output)

    def test_folders_and_variables_carry_over(self):
        self.good("cd /usr")
        self.good('word="kept" && export other=too')
        self.assertEqual(self.good('echo "$PWD $word $other"'), "/usr kept too")

    def test_a_file_written_in_the_guide_arrives_unchanged(self):
        body = "<!DOCTYPE html>\n<h1>It's 100% \"sure\" & $HOME `stays` \\ put!</h1>\n\n:80 {\n    root * /var/www\n}"
        self.good("mkdir -p /tmp/practice")
        self.assertEqual(self.good(f"tee /tmp/practice/page <<'EOF'\n{body}\nEOF"), body)
        self.assertEqual(Path("/tmp/practice/page").read_text(), body + "\n")

    def test_a_long_file_arrives_whole(self):
        body = "\n".join(f"{n:04} " + "x" * 70 for n in range(300))
        self.good(f"cat > /tmp/practice-long <<'EOF'\n{body}\nEOF")
        self.assertEqual(Path("/tmp/practice-long").read_text(), body + "\n")

    def test_commands_over_several_lines(self):
        self.assertEqual(self.good("echo one \\\n    two"), "one two")
        self.assertEqual(self.good("echo one &&\n    echo two"), "one\ntwo")
        self.assertEqual(self.good("# a comment first\necho one"), "one")
        self.assertEqual(self.good("\necho one\n# a comment last"), "one")
        self.assertEqual(self.good("echo again"), "again")

    def test_a_question_gets_its_answer(self):
        ran = self.run_it(
            "read -p 'Continue? [Y/n] ' a && read -p 'Name: ' b && echo \"got $a $b.\"",
            Prompt("Continue? [Y/n]", "y", True), Prompt("Name:", "", True),
        )
        self.assertIsNone(ran.problem)
        self.assertEqual(ran.output.splitlines()[-1], "got y .")
        self.assertEqual([a["answer"] for a in ran.answers], ["y", ""])

    def test_the_answer_waits_for_the_question(self):
        # Like apt, this throws away anything typed too early
        ran = self.run_it(
            "sleep 1 && python3 -c 'import termios; termios.tcflush(0, termios.TCIFLUSH); print(\"got\", input(\"Sure? \"))'",
            Prompt("Sure?", "yes", True),
        )
        self.assertIsNone(ran.problem)
        self.assertIn("got yes", ran.output)

    def test_an_optional_question_can_stay_away(self):
        self.assertEqual(self.good("echo fine", Prompt("Sure?", "y", False)), "fine")

    def test_a_question_that_never_comes_is_a_failure(self):
        self.assertIn("never did", self.run_it("echo fine", Prompt("Sure?", "y", True)).problem)

    def test_the_question_in_ordinary_output_isnt_answered(self):
        for command in ("echo 'Sure?' && echo more", "echo 'Sure? Yes.' && sleep 2"):
            ran = self.run_it(command, Prompt("Sure?", "y", True))
            self.assertIn("never did", ran.problem)
            self.assertEqual(ran.answers, [])

    def test_a_question_with_a_line_break_after_it(self):
        ran = self.run_it("echo 'Press Enter to go on.' && read a", Prompt("Press Enter", "", True))
        self.assertIsNone(ran.problem)
        self.assertEqual(len(ran.answers), 1)

    def test_a_reset_prompt_doesnt_confuse_it(self):
        self.good("PS1='$ '")
        self.assertEqual(self.good("echo one"), "one")
        self.good("PS0='' PS1='> '")
        self.assertEqual(self.good("echo two"), "two")
        self.assertIn("error code 1", self.run_it("false").problem)

    def test_a_question_the_guide_doesnt_mention_is_a_failure(self):
        ran = self.run_it("read -p 'Which one? ' a", Prompt("Sure?", "y", False), quiet=2)
        self.assertIn("doesn't mention: Which one?", ran.problem)
        self.assertIsNone(ran.exit)

    def test_time_limits(self):
        self.assertIn("nothing happened for 1 seconds", self.run_it("sleep 60", quiet=1).problem)
        self.setUp()
        self.assertIn("it ran for 2 seconds", self.run_it("while true; do echo x; sleep 0.05; done", limit=2).problem)

    def test_a_flood_of_output_still_hits_the_limit(self):
        began = time.monotonic()
        self.assertIn("it ran for 3 seconds", self.run_it("yes", limit=3).problem)
        self.assertLess(time.monotonic() - began, 10)

    def test_a_command_bash_cant_read(self):
        ran = self.run_it("echo )")
        self.assertIsNotNone(ran.problem)
        self.assertIn("syntax error", ran.output)

    def test_history_shortcuts_work_as_they_do_for_a_reader(self):
        ran = self.run_it('echo "wow!nothing-like-this"')
        self.assertIsNotNone(ran.problem)
        self.assertIn("event not found", ran.output)

    def test_an_answer_nobody_reads_is_noticed(self):
        for answer in ("true", ""):
            ran = self.run_it("printf 'Sure? ' && sleep 2", Prompt("Sure?", answer, True))
            self.assertIn("as a command", ran.problem)

    def test_two_commands_in_one_paste_never_pass(self):
        self.assertIsNotNone(self.run_it("false\ntrue").problem)

    def test_a_closed_login_is_noticed(self):
        self.assertIn("login closed", self.run_it("exit").problem)
        self.assertIn("login closed", self.run_it("echo hello").problem)

    def test_a_login_that_never_starts(self):
        with self.assertRaises(SessionError):
            Session(["false"]).start(timeout=5)
        with self.assertRaises(SessionError):
            Session(["sleep", "30"]).start(timeout=1)


if __name__ == "__main__":
    unittest.main()
