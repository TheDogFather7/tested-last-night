"""Guides and their checks.

A guide is a folder with two files. `guide.md` is the page people read, and
`checks.toml` holds the results to check. `docs/guide-format.md` describes both.

This reads them for the runner. Run it by itself to check their format:

    python3 runner/guide.py                 every guide
    python3 runner/guide.py guides/caddy    one guide
"""

import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

GUIDES = Path(__file__).resolve().parent.parent / "guides"

# The names readers see for the systems in machine.py
TITLES = {"debian-13": "Debian 13", "ubuntu-26.04": "Ubuntu 26.04"}

NOT_TESTED = "(not tested)"


@dataclass
class Prompt:
    text: str
    answer: str
    always: bool  # "When it asks" has to come up. "If it asks" may not.


@dataclass
class Command:
    text: str
    line: int
    prompts: list = field(default_factory=list)


@dataclass
class Step:
    name: str
    line: int
    systems: tuple = tuple(TITLES)
    commands: list = field(default_factory=list)


@dataclass
class Check:
    step: str
    name: str
    run: str | None = None
    visit: str | None = None
    blocked_port: int | None = None
    shows: str | None = None
    after_restart: bool = False


# --- The guide --------------------------------------------------------------


def command_problem(text):
    """What's wrong with the command in a block, or None."""
    count, continues, endings, shell = 0, False, [], []
    for line in text.splitlines():
        if endings:  # Inside a file written with <<'EOF'
            if line == endings[0]:
                endings.pop(0)
            continue
        if not continues and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if not continues:
            count += 1
        shell.append(line)
        endings = [m[2] for m in re.finditer(r"(?<!<)<<-?\s*(['\"]?)\\?([\w-]+)\1", line)]
        # A space after the backslash breaks the command, so it doesn't count as one
        continues = line.endswith("\\") or line.rstrip().endswith(("|", "&&"))
    if count == 0:
        return "this block has no command in it"
    if endings:
        return f"the text that should end with {endings[0]} never does"
    if count > 1:
        return "put each command in a block of its own, so a failure names the right one"
    if continues:
        return "this command stops partway through"
    if "\t" in text:
        return "use spaces, not tabs. Pasted into a terminal, a tab can trigger autocomplete"
    code = bare("\n".join(shell))
    if re.search(r"['\"]", code):
        return "a quote in this command never closes"
    if re.search(r";|\|\||&", re.sub(r"&&|[<>|]&|&>", " ", code)):
        return "; || and & can hide a failure. Use a block for each command, or join them with &&"
    for line in code.split("&&"):
        parts = [part.replace("(", " ").split() for part in line.split("|")]
        if any(set(part[:3]) & {"curl", "wget"} for part in parts[:-1]):
            return "a pipe hides a failed download. Save it to a file, then use the file"
        for words in (after_sudo(part)[0] for part in parts):
            if words[:1] != ["curl"]:
                continue
            if not curl_has(words, "f", "fail(-with-body)?"):
                return "curl needs -f. Without it, a dead link saves an error page and a later step gets the blame"
            if "localhost" not in text and not curl_has(words, "L", "location(-trusted)?"):
                return "curl needs -L. Without it, a link that has moved saves an empty file and a later step gets the blame"
        if "<<" in line.replace("<<<", "") and any(set(part) & {"bash", "sh", "psql"} for part in parts):
            return "lines passed to another program can fail unnoticed. Use a block for each command"
        if len(parts) == 1 and opens_shell(parts[0]):
            return "this opens another shell, and the runner can't follow the guide in there"
    return None


def bare(shell):
    """A command without its comments, and with x in place of anything quoted or escaped."""

    def swap(m):
        return " " if m[0] == "\\\n" else "" if m[0].startswith("#") else "x"

    return re.sub(r"\\.|'[^']*'|\"(?:\\.|[^\"\\])*\"|(?<!\S)#[^\n]*", swap, shell, flags=re.S)


def curl_has(words, letter, name):
    """Whether curl got an option, by its letter or its name. After some letters, the rest is a value, as in `-ofile`."""
    return any(re.fullmatch(rf"-[^-AbcCdDeEFhHKmoPQrtTuUwxXyYz]*{letter}.*|--({name})", word) for word in words)


def after_sudo(words):
    """A command without the variables and the sudo in front of it, and whether that sudo opens a shell."""
    while words and re.match(r"\w+=", words[0]):
        words = words[1:]
    asks_for_shell = False
    if words[:1] == ["sudo"]:
        words = words[1:]
        while words and words[0].startswith("-"):
            option, words = words[0], words[1:]
            asks_for_shell |= bool(re.fullmatch(r"-[a-zA-Z]*[is][a-zA-Z]*|--login|--shell", option))
            if re.fullmatch(r"-[a-zA-Z]*[ugpChDRT]|--user|--group", option):
                words = words[1:]  # That option's value
    return words, asks_for_shell


def opens_shell(words):
    """Whether a command leaves the reader in another shell, as `sudo -i` does."""
    words, asks_for_shell = after_sudo(words)
    if not words:
        return asks_for_shell
    name, rest = words[0], words[1:]
    if name in ("exec", "newgrp"):
        return True
    if name == "su":
        return not {"-c", "--command"} & set(rest)
    if name == "docker":
        return len(rest) > 1 and rest[-1] in ("bash", "sh")
    return name in ("bash", "sh") and all(re.fullmatch(r"-[ils]+|--login", word) for word in rest)


def read_guide(text):
    """Read a guide. Returns its title, its steps and a list of problems."""
    title, steps, problems = None, [], []
    section = ""  # The "##" heading we're under
    before = ""  # The line above this one
    step = command = fence = None
    steps_seen = 0

    def problem(message, line=None):
        problems.append(f"guide.md line {line or number}: {message}")

    for number, line in enumerate(text.splitlines(), 1):
        above, before = before, line
        # Inside a code block
        if fence:
            if re.fullmatch(rf" {{0,3}}{fence['mark'][0]}{{{len(fence['mark'])},}}\s*", line):
                if fence["runs"]:
                    body = "\n".join(fence["body"])
                    if message := command_problem(body):
                        problem(message, fence["line"])
                    if message != "this block has no command in it":
                        command = Command(body, fence["line"] + 1)
                        step.commands.append(command)
                fence = None
            else:
                fence["body"].append(line)
            continue

        # The start of a code block
        if m := re.match(r"(\s*)(`{3,}|~{3,})\s*(.*?)\s*$", line):
            indent, mark, language = m.groups()
            fence = {"mark": mark, "line": number, "body": [], "runs": False}
            if indent:
                problem("start code blocks at the beginning of the line")
            if section == "Steps":
                if step is None:
                    problem("this code block comes before the first step")
                elif language == "bash":
                    fence["runs"] = True
                elif language != "text":
                    problem(f"mark this block as bash to run it or text to only show it, not {language or 'nothing'}")
            elif language != "text" and not section.endswith(NOT_TESTED):
                problem(f"nothing here gets tested. Move it into a step, or end the section's heading with {NOT_TESTED}")
            continue

        # Headings
        if m := re.match(r"\s{0,3}(#{1,6})(?:\s+(.*?))?(?:\s+#+)?\s*$", line):
            level, name = len(m[1]), (m[2] or "").strip()
            if level == 1:
                if title is not None:
                    problem("a guide has one title")
                title = name
                if not name:
                    problem("the title is empty")
            elif level == 2:
                section, step, command = name, None, None
                steps_seen += name == "Steps"
                if name == "Steps" and steps_seen > 1:
                    problem('a guide has one "## Steps" section')
            elif section == "Steps":
                if level > 3:
                    problem('a step starts with "###" and has no smaller headings inside it')
                    continue
                step, command = Step(name, number), None
                if not name:
                    problem("this step has no name")
                elif any(name == other.name for other in steps):
                    problem(f'another step is already called "{name}"')
                steps.append(step)
            continue

        # Anything a reader would see differently from the runner. Inline code is exempt from the last one.
        if "```" in line or "~~~" in line:
            problem("a code block can't sit inside a quote, a list or a sentence")
        if re.fullmatch(r"\s{0,3}(=+|-{2,})\s*", line):
            problem("no underlined headings or dividing lines. Start headings with #")
        if re.search(r"<[A-Za-z/!?]", re.sub(r"`[^`]*`", "", line)):
            problem("no HTML or hidden comments, because readers and the runner have to see the same thing")

        if re.match(r"\s{0,3}\[[^\]]+\]:", line):
            problem("no link lists or footnotes, because parts of them don't show on the page. Put links in the text")

        indented = line.strip() and re.match(r"( {4}|\t)", line)
        if indented and (section == "Steps" or not above.strip() and not section.endswith(NOT_TESTED)):
            problem("text indented this far can turn into a code block that never runs")
        if section != "Steps":
            continue

        words = line.strip()
        if m := re.fullmatch(r"\*\*([^*]+)\*\*", words):
            systems = [key for key, name in TITLES.items() if m[1] == f"{name} only."]
            if not systems:
                choices = " or ".join(f"**{name} only.**" for name in TITLES.values())
                problem(f"a line in bold has to be {choices}")
            elif step is None or step.commands or step.systems != tuple(TITLES):
                problem("this line goes once, at the top of a step")
            else:
                step.systems = tuple(systems)
        elif re.search(r"\bonly\b", words, re.I) and any(name in words for name in TITLES.values()):
            problem(f"put this on a line of its own, exactly as **{TITLES['debian-13']} only.**")
        elif re.search(r"\b(ask|answer|prompt)(s|ed|ing)?\b", words, re.I):
            m = re.fullmatch(r"(When|If) it asks `([^`]+)`, (?:answer `([^`]+)`|press Enter)\.", words)
            if not m:
                problem("write a prompt on a line of its own, as: When it asks `question`, answer `y`.")
            elif command is None:
                problem("a prompt goes below the command that asks it")
            else:
                command.prompts.append(Prompt(m[2], m[3] or "", m[1] == "When"))

    if fence:
        problem("this code block never ends", fence["line"])
    if title is None:
        problems.append("guide.md: there's no title")
    if not steps_seen:
        problems.append('guide.md: there\'s no "## Steps" section')
    elif not steps:
        problems.append("guide.md: there are no steps")
    for step in steps:
        if not step.commands:
            problem(f'the step "{step.name}" has no command', step.line)
    return title, steps, problems


# --- The checks -------------------------------------------------------------


def read_checks(text):
    """Read a checks file. Returns the required steps for each system, the checks and a list of problems."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        return {}, [], [f"checks.toml: {e}"]
    required, checks, problems = {}, [], []

    for key in data.keys() - {"required_steps", "check"}:
        problems.append(f'checks.toml: "{key}" isn\'t part of the format')

    table = data.get("required_steps")
    if not isinstance(table, dict):
        table = {}
    for key in table.keys() - TITLES.keys():
        problems.append(f'checks.toml: [required_steps] has an unknown system, "{key}". Put the name in quotes')
    for system in TITLES:
        names = table.get(system)
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            problems.append(f"checks.toml: [required_steps] needs a list of step names for {system}")
            continue
        required[system] = names
        for name in sorted({n for n in names if names.count(n) > 1}):
            problems.append(f'checks.toml: "{name}" is listed twice for {system}')

    entries = data.get("check")
    if not isinstance(entries, list) or not entries or not all(isinstance(e, dict) for e in entries):
        problems.append("checks.toml: there are no checks. Each one starts with [[check]]")
        entries = []
    for number, entry in enumerate(entries, 1):
        label = f'"{entry["name"]}"' if entry.get("name") else f"number {number}"
        found = check_problems(entry)
        if any(entry.get("name") == other.name for other in checks):
            found.append("another check has the same name")
        problems += [f"checks.toml: check {label}: {message}" for message in found]
        if not found:
            checks.append(Check(**entry))
    return required, checks, problems


def check_problems(entry):
    """What's wrong with one check."""
    found = []
    kinds = {
        "step": str, "name": str, "run": str, "visit": str, "blocked_port": int, "shows": str, "after_restart": bool,
    }
    for key, value in entry.items():
        if key not in kinds:
            found.append(f'"{key}" isn\'t part of the format')
        elif type(value) is not kinds[key]:
            found.append(f"{key} has the wrong kind of value")
        elif value == "" or (kinds[key] is str and not value.strip()):
            found.append(f"{key} is empty")
    for key in ("step", "name"):
        if key not in entry:
            found.append(f"{key} is missing")
    if sum(key in entry for key in ("run", "visit", "blocked_port")) != 1:
        found.append("it needs exactly one of run, visit or blocked_port")
    if found:
        return found
    if "visit" in entry:
        try:
            url = urlsplit(entry["visit"])
            good = url.scheme == "http" and url.hostname == "server" and url.port != 0
        except ValueError:
            good = False
        if not good:
            found.append("visit has to be an address like http://server/. The runner can't visit https yet")
        if "shows" not in entry:
            found.append("visit needs shows, or a wrong page would pass")
    if "blocked_port" in entry:
        if not 1 <= entry["blocked_port"] <= 65535:
            found.append("blocked_port isn't a port number")
        if "shows" in entry:
            found.append("blocked_port has nothing to show")
    return found


# --- Both together ----------------------------------------------------------


def compare(steps, required, checks):
    """Find checks and required steps that the guide doesn't have."""
    problems = []
    by_name = {step.name: step for step in steps}
    for system, names in required.items():
        for name in names:
            if name not in by_name:
                problems.append(f'checks.toml: {system} requires the step "{name}", which isn\'t in the guide')
            elif system not in by_name[name].systems:
                problems.append(f'checks.toml: {system} requires the step "{name}", but the guide skips it there')
    for check in checks:
        if check.step not in by_name:
            problems.append(f'checks.toml: check "{check.name}" belongs to the step "{check.step}", which isn\'t in the guide')
    return problems


def load(folder):
    """Read a guide's folder. Returns its title, steps, required steps, checks and a list of problems."""
    texts, problems = {}, []
    for name in ("guide.md", "checks.toml"):
        try:
            texts[name] = (Path(folder) / name).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            problems.append(f"{name}: can't be read ({type(e).__name__})")
    if problems:
        return None, [], {}, [], problems
    title, steps, guide_problems = read_guide(texts["guide.md"])
    required, checks, checks_problems = read_checks(texts["checks.toml"])
    problems = guide_problems + checks_problems + compare(steps, required, checks)
    return title, steps, required, checks, problems


def report(folder):
    """Print what's in a guide and what's wrong with it. Returns True if nothing is."""
    title, steps, required, checks, problems = load(folder)
    print(f"{Path(folder).name}: {title or 'no title'}")
    for step in steps:
        only = "" if len(step.systems) == len(TITLES) else f", {TITLES[step.systems[0]]} only"
        commands = f"{len(step.commands)} command{'s' if len(step.commands) != 1 else ''}"
        print(f"  {step.name or '(no name)'} ({commands}{only})")
        for check in checks:
            if check.step == step.name:
                print(f"    check: {check.name}{' (after a restart)' if check.after_restart else ''}")
        for system in step.systems:
            if required and step.name not in required.get(system, []):
                print(f"    note: not a required step on {TITLES[system]}")
    for message in problems:
        print(f"  PROBLEM: {message}")
    print(f"  {'OK' if not problems else f'{len(problems)} to fix'}")
    return not problems


def main(arguments):
    folders = [Path(a) for a in arguments] or sorted(p for p in GUIDES.glob("*") if p.is_dir())
    if not folders:
        print("There are no guides to check")
        return 1
    return 0 if all([report(folder) for folder in folders]) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
