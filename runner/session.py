"""One long login that follows a guide the way a reader would.

The runner opens a real terminal, pastes each command into an ordinary bash
prompt and watches the screen. It answers a question only once the question is
on the screen and everything has gone quiet.

To know when a command starts and ends, it adds two invisible marks to bash's
own prompt settings. A terminal ignores them, and nobody can type them by
accident, because each session makes up its own secret word.
"""

import codecs
import os
import re
import secrets
import select
import subprocess
import time
from dataclasses import dataclass, field

COLUMNS, ROWS = 120, 40

SETTLE = 0.5  # Seconds without output before a question counts as waiting for an answer
SETTLE_LONG = 10  # The same, when the cursor has moved on to an empty line. Few questions do that
QUIET = 180  # Seconds without output before a command counts as stuck
LIMIT = 900  # Seconds a command can take in all

KEEP_LINES = 4000  # A longer output loses its middle
KEEP_COLUMNS = 4000


class SessionError(Exception):
    """The login never got as far as a shell prompt."""


@dataclass
class Ran:
    """What happened to one command."""

    output: str
    seconds: float
    exit: int | None = None
    answers: list = field(default_factory=list)
    problem: str | None = None  # What went wrong, or None
    stuck: bool = False  # It never finished, so the runner gave up on it


def plain(text):
    """Text with every run of spaces and line breaks turned into one space."""
    return " ".join(text.split())


# --- What's on the screen ---------------------------------------------------


class Screen:
    """Turns what a terminal receives into the lines a reader would see.

    It understands just enough for a log: progress bars that redraw a line, and
    colours and window titles to leave out. It isn't a full terminal.
    """

    def __init__(self, word):
        self.word = word
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.held = ""  # The start of a control code whose end hasn't arrived
        self.can_paste = False  # bash is at its prompt and accepts a paste
        self.phase = "idle"  # idle, typed, running, done or stray
        self.status = None
        self.clear()

    def clear(self):
        self.lines, self.line, self.column = [], "", 0
        self.dropped = 0
        self.away = False  # Drawing somewhere else, such as a progress bar at the bottom
        self.answered_line, self.answered_column = 0, 0

    def begin(self):
        """A command is about to be typed."""
        self.clear()
        self.phase, self.status = "typed", None

    def feed(self, data):
        text = self.held + self.decoder.decode(data)
        self.held = ""
        at = 0
        while at < len(text):
            if text[at] == "\x1b":
                end = self.control_code(text, at)
                if end is None:
                    self.held = text[at:]
                    return
                at = end
                continue
            m = re.compile(r"[^\x00-\x1f\x7f]+").match(text, at)
            if m:
                self.write(m[0])
                at = m.end()
                continue
            self.control_character(text[at])
            at += 1

    def write(self, text):
        if self.away or self.phase in ("done", "stray"):  # After a command comes bash's next prompt
            return
        line = self.line.ljust(self.column)
        self.line = (line[:self.column] + text + line[self.column + len(text):])[:KEEP_COLUMNS]
        self.column = min(self.column + len(text), KEEP_COLUMNS)

    def control_character(self, character):
        if character == "\n":
            self.away = False
            self.lines.append(self.line.rstrip())
            self.line, self.column = "", 0
            if len(self.lines) > KEEP_LINES:
                cut = KEEP_LINES // 4
                del self.lines[cut:2 * cut]
                self.dropped += cut
        elif self.away:
            pass
        elif character == "\r":
            self.column = 0
        elif character == "\b":
            self.column = max(0, self.column - 1)
        elif character == "\t":
            self.write(" " * (8 - self.column % 8))

    def control_code(self, text, start):
        """Deal with the control code at `start`. Returns where it ends, or None if there's more to come."""
        kind = text[start + 1:start + 2]
        if not kind:
            return None
        if kind in "]PX^_":  # A string that runs until its own end mark
            m = re.compile(r"\x1b[\]PX^_]([^\x07\x1b]*)(\x07|\x1b\\)").match(text, start)
            if m:
                self.mark(m[1])
                return m.end()
            body = re.compile(r"\x1b.[^\x07\x1b]*\x1b?").match(text, start)
            if body.end() == len(text) and len(text) - start < 5000:
                return None
            return start + 2  # Not a real one
        if kind == "[":
            m = re.compile(r"\x1b\[([0-?]*)[ -/]*([@-~])").match(text, start)
            if m:
                self.cursor(m[1], m[2])
                return m.end()
            body = re.compile(r"\x1b\[[0-?]*[ -/]*").match(text, start)
            return None if body.end() == len(text) and len(text) - start < 100 else start + 2
        m = re.compile(r"\x1b[ -/]*[0-~]").match(text, start)
        if not m:
            return None if len(text) - start < 5 else start + 1
        if m[0] == "\x1b7":
            self.away = True
        elif m[0] == "\x1b8":
            self.away = False
        return m.end()

    def cursor(self, numbers, letter):
        if numbers == "?2004":
            self.can_paste = letter == "h"
        elif self.away:
            pass
        elif letter == "K":
            if numbers in ("", "0"):
                self.line = self.line[:self.column]
            elif numbers == "2":
                self.line = ""
        elif letter == "G" and (numbers or "1").isdigit():
            self.column = min(max(int(numbers or 1) - 1, 0), KEEP_COLUMNS)

    def mark(self, body):
        """One of the marks that say a command started or ended."""
        parts = body.split(";")
        if parts[:2] != ["7777", self.word]:
            return
        if self.phase == "typed" and parts[2] == "start":
            self.clear()  # Everything so far was the command itself being typed
            self.phase = "running"
        elif self.phase in ("idle", "typed", "running") and parts[2] == "done":
            self.status = int(parts[3])
            if self.phase == "running":
                self.phase = "done"
        else:
            self.phase = "stray"  # bash got a line that the runner didn't mean for it

    def answered(self):
        """A question was just answered, so don't look at it again."""
        self.answered_line = self.dropped + len(self.lines)
        self.answered_column = len(self.line)

    def asking(self):
        """The last line with anything on it since the last answer, and whether the cursor is still on it."""
        number = self.dropped + len(self.lines)
        for line in [self.line, *reversed(self.lines[-20:])]:
            if number < self.answered_line:
                break
            if number == self.answered_line:
                line = line[self.answered_column:]
            if line.strip():
                return plain(line), number == self.dropped + len(self.lines)
            number -= 1
        return "", False

    def text(self):
        lines = [*self.lines, self.line.rstrip()]
        if self.dropped:
            cut = KEEP_LINES // 4
            lines[cut:cut] = [f"[{self.dropped} lines left out here]"]
        return "\n".join(lines).strip("\n")


# --- The login --------------------------------------------------------------


class Session:
    """A login that stays open. `command` is what opens it, such as `ssh -tt ...`."""

    def __init__(self, command, timeout=60):
        self.command, self.timeout = command, timeout
        self.process = None
        self.terminal = None
        self.closed = False
        self.screen = Screen(secrets.token_hex(8))

    def __enter__(self):
        try:
            self.start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_):
        self.close()

    def start(self):
        """Open the login and wait for bash's prompt."""
        import fcntl  # These three don't exist on Windows, where some of the tests run
        import pty
        import termios
        import struct

        self.terminal, theirs = pty.openpty()
        try:
            fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
            self.process = subprocess.Popen(
                ["setsid", "--ctty", *self.command],
                stdin=theirs, stdout=theirs, stderr=theirs,
                env={**os.environ, "TERM": "xterm-256color"},
            )
        finally:
            os.close(theirs)

        end = time.monotonic() + self.timeout
        self.wait_for(lambda: self.screen.can_paste, end)
        # bash shows PS0 when a command starts, and PS1 when it's ready for the next one. The marks
        # go in front of what's there, and go back if the guide resets it, as `source ~/.bashrc` does.
        # The space in front keeps the line out of the history.
        word = self.screen.word
        mark = rf"\e]7777;{word};"
        self.send(
            rf""" PROMPT_COMMAND+=('[[ $PS0 == *{word}* ]] || PS0="{mark}start\a$PS0"; """
            rf"""[[ $PS1 == *{word}* ]] || PS1="\[{mark}done;\$?\a\]$PS1"')""" + "\r"
        )
        self.wait_for(lambda: self.screen.status is not None, end)

    def wait_for(self, ready, end):
        while not ready():
            if self.closed:
                raise SessionError(f"the login closed before it was ready: {plain(self.screen.text())}")
            if time.monotonic() > end:
                raise SessionError(f"no shell prompt in time: {plain(self.screen.text())}")
            self.pump(0.1)

    def pump(self, wait):
        """Read what has arrived. Returns True if anything did."""
        if self.closed:
            time.sleep(wait)
            return False
        if not select.select([self.terminal], [], [], wait)[0]:
            return False
        try:
            data = os.read(self.terminal, 65536)
        except OSError:  # How Linux says the other end is gone
            data = b""
        if not data:
            self.closed = True
            return False
        self.screen.feed(data)
        return True

    def send(self, text):
        data = text.encode()
        while data and not self.closed:
            # A little at a time, reading in between, so neither side fills up and blocks
            try:
                data = data[os.write(self.terminal, data[:256]):]
            except OSError:
                self.closed = True
            self.pump(0)

    def run(self, command, prompts=(), limit=LIMIT, quiet=QUIET):
        """Paste a command, answer its questions and wait for it to finish."""
        screen = self.screen
        began = last = time.monotonic()
        waiting, answers = list(prompts), []

        def ran(problem=None, exit=None, stuck=False):
            return Ran(screen.text(), round(time.monotonic() - began, 1), exit, answers, problem, stuck)

        screen.begin()
        # These two codes are how a terminal tells bash that text was pasted, not typed
        self.send(f"\x1b[200~{command}\x1b[201~\r")

        while screen.phase in ("typed", "running"):
            if self.pump(0.1):
                last = time.monotonic()
            if self.closed:
                return ran("the login closed while this command was running")
            now = time.monotonic()
            idle = now - last

            if screen.phase == "running" and idle >= SETTLE:
                shown, there = screen.asking()
                prompt = next((p for p in waiting if plain(p.text) in shown), None)
                if prompt and idle >= (SETTLE if there else SETTLE_LONG):
                    screen.answered()
                    self.send(prompt.answer + "\r")
                    waiting.remove(prompt)
                    answers.append({"question": prompt.text, "answer": prompt.answer})
                    last = time.monotonic()
                    continue

            # bash came back to its prompt without running anything
            if screen.phase == "typed" and screen.status is not None and idle >= 2:
                return ran("bash didn't accept this command", screen.status or None)

            if screen.phase in ("typed", "running") and (idle >= quiet or now - began >= limit):
                how_long = f"nothing happened for {quiet} seconds" if idle >= quiet else f"it ran for {limit:.0f} seconds"
                shown = screen.line.strip()
                if shown:
                    expected = " or ".join(repr(p.text) for p in waiting)
                    return ran(
                        f"{how_long}, and it may be waiting for an answer the guide doesn't mention: {plain(shown)!r}"
                        + (f". The guide expects {expected}" if expected else ""), stuck=True,
                    )
                return ran(f"{how_long}, and it didn't finish", stuck=True)

        # An answer nobody read is left in the terminal, and bash takes it as a command. That can
        # show up before or after this point
        unread = "it never read an answer, so bash took that answer as a command"
        status = screen.status
        result = ran(exit=status)
        if screen.phase == "stray":
            result.problem = unread if answers else "bash ran more than one command here"
        elif status != 0:
            result.problem = f"it ended with error code {status}"
        elif missing := [p.text for p in waiting if p.always]:
            result.problem = f"the guide says it asks {missing[0]!r}, but it never did"
        else:
            end = time.monotonic() + (SETTLE if answers else 0)
            while time.monotonic() < end and screen.phase == "done":
                self.pump(0.1)
            if screen.phase == "stray":
                result.problem = unread
        return result

    def close(self):
        self.closed = True
        if self.terminal is not None:  # This comes first, because bash ignores being asked to stop
            os.close(self.terminal)
            self.terminal = None
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(10)
