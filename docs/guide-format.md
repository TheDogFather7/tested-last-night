# Guide format

Each guide is a folder in `guides/` with two files:

- `guide.md` is the page people read. It holds everything the reader does.
- `checks.toml` holds the results to check, and the steps that have to run.

Everything the runner takes from `guide.md` is text the reader sees too. There are no hidden comments, so the page and the test can't drift apart.

To check the format of every guide:

```
python3 runner/guide.py
```

It prints each step with its checks, then `OK` or a list of what to fix. It needs Python 3.11 or newer and nothing else. It only reads the files, so it can't tell if a command works.

## The guide

````markdown
# Title

What the reader will have at the end.

## Before you start

## Steps

### Install the tools

**Debian 13 only.**

```bash
sudo apt install hello
```

If it asks `Continue? [Y/n]`, answer `y`.

### Say hello

```bash
hello
```

It prints this:

```text
Hello, world!
```

## Say it in French (not tested)
````

**Steps**

- Every `###` heading under `## Steps` is a step, and the heading is its name. Checks find a step by that name, so there are no numbers and no two steps share a name.
- Every step has at least one command.
- Steps run from top to bottom in one login, so `cd` and variables carry over from one step to the next.
- Steps run on both systems. If one is for a single system, its first line is `**Debian 13 only.**` or `**Ubuntu 26.04 only.**`

**Commands**

- A `bash` block gets run. A `text` block is only shown. No other kind is allowed in a step, so a typo can't make the runner skip a command.
- Each block holds one command. A failure then points at the command that caused it. Join commands with `&&` if they belong together, but not with `;`, `||` or `&`, which can hide a failure. A command can take up several lines if they end in `\`, `&&` or `|`, or if it writes a file with `<<'EOF'`.
- Write download addresses out in full, not in a variable. The runner uses them to tell a server that's down from a broken guide.
- Commands are indented with spaces. Pasted into a terminal, a tab can trigger autocomplete.
- No command that opens another shell, such as `sudo -i`, `su - postgres`, `newgrp docker` or `exec bash`. The runner can't follow the guide in there.
- Avoid pipes, because only the last command in one decides if the line worked. A download can't go into a pipe at all. When `curl` fails in `curl ... | sudo tee ...`, a dead link goes unnoticed, so save it to a file first.
- Give `curl` its `-f` option, and `-L` too unless the page is on `localhost`. Without them, a dead link saves the server's error page and a link that has moved saves an empty file, as if nothing happened. Then a later step gets the blame.
- Don't pass `bash`, `sh` or `psql` a list of commands with `<<'EOF'`. One of them can fail unnoticed.
- A command mentioned in a sentence doesn't get run. If the reader has to run it, give it a block.

**Prompts**

A prompt goes below the command that asks it, on a line of its own:

- "When it asks `question`, answer `y`." The question has to come up.
- "If it asks `question`, answer `y`." It may not come up. Some prompts only show on one system.
- "When it asks `question`, press Enter."

The question is copied from the screen. Part of it is enough, as long as no other prompt contains the same words. Each prompt line answers one question, so a question that comes up twice needs two. In a step, any other sentence with the words "ask", "answer" or "prompt" is an error. That catches a prompt written some other way, which the runner would miss.

**Other sections**

Commands and config outside `## Steps` never get run. A section that has any needs a heading that ends in `(not tested)`, so readers know. The checker can't tell what's inside a `text` block, so check those yourself.

**Keep out of guides**

- Commands that print a key or a password, because the test logs are public.
- `ping` to the internet, because GitHub's machines may block it.

## The checks

```toml
[required_steps]
"debian-13" = ["Install the tools", "Say hello"]
"ubuntu-26.04" = ["Say hello"]

[[check]]
step = "Say hello"
name = "It says hello"
run = "hello"
shows = "Hello"
```

**Required steps** are the ones that have to run on each system. A run fails if one is missing or skipped, so nobody can fix a guide by dropping a step. The guide can have more steps than these.

**Every check has** a `step`, a `name` and exactly one of these:

| Key | It passes when |
|---|---|
| `run` | The command finishes without an error on the server. It gets a login of its own, so it can't affect the guide |
| `visit` | The page loads from outside the server. `server` stands for the server's address, as in `http://server/` |
| `blocked_port` | A program is listening on that port and answers on the server itself, but can't be reached from outside. The runner starts that program for the check and stops it afterwards. Pick a port that nothing from the guide uses, or only on `127.0.0.1` |

It can also have:

- `shows`: text that has to be in the output or on the page. `visit` always needs it, so a wrong page can't pass.
- `after_restart = true`: run this check at the very end, after the server has restarted. Without it, a check runs right after its step.

A step without a check still has to finish without an error.

`visit` only works with `http` for now.

Checks test what the reader wants, such as "the page loads". A check on a package name or a version would break on a harmless change, and the repairer can't edit checks.

## Room for later guides

Guide four has steps on the reader's own computer, and guide five needs a second machine. The place for that is the line at the top of a step, such as `**On your own computer.**` The checker rejects that line until the runner can do it.
