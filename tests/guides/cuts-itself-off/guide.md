# Practice: a server that cuts itself off

This guide is only here to test the runner. Its firewall blocks everything going out, so the download after it can't work. The error looks like a network failure, but the guide is to blame.

## Steps

### Install the tools

```bash
sudo apt update
```

```bash
sudo apt install curl ufw
```

If it asks `Continue? [Y/n]`, answer `y`.

### Block too much

```bash
sudo ufw default deny outgoing
```

```bash
sudo ufw allow OpenSSH
```

```bash
sudo ufw enable
```

When it asks `Proceed with operation (y|n)?`, answer `y`.

### Download something

```bash
curl -fsSL -o /tmp/page https://www.debian.org/
```
