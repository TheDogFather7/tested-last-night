# Practice: everything works

This guide is only here to test the runner. It uses everything the format allows, and it should pass.

## Steps

### Remember things

```bash
mkdir -p ~/practice && cd ~/practice
```

```bash
greeting="Hello from practice"
```

### Use them

This only works in the same login, because it needs the folder and the variable from the last step.

```bash
test "$(basename "$PWD")" = practice && echo "$greeting"
```

### Skip this on Debian

**Ubuntu 26.04 only.**

```bash
touch ~/practice/ubuntu
```

### Skip this on Ubuntu

**Debian 13 only.**

```bash
touch ~/practice/debian
```

### Install a firewall

```bash
sudo apt update
```

```bash
sudo apt install ufw cowsay
```

If it asks `Continue? [Y/n]`, answer `y`.

### Put a page online

```bash
sudo mkdir -p /srv/practice
```

```bash
sudo tee /srv/practice/index.html <<'EOF'
<!DOCTYPE html>
<title>Practice</title>
<h1>It's working! 100% "sure" & $HOME stays as it is</h1>
EOF
```

```bash
sudo tee /etc/systemd/system/practice.service <<'EOF'
[Service]
ExecStart=/usr/bin/python3 -m http.server 80 --directory /srv/practice

[Install]
WantedBy=multi-user.target
EOF
```

```bash
sudo systemctl enable --now practice
```

### Run something private

This one listens on the port that the checks try from outside, but only for the server itself.

```bash
sudo systemd-run --unit=private python3 -m http.server 8080 --bind 127.0.0.1
```

### Turn on the firewall

```bash
sudo ufw allow OpenSSH
```

```bash
sudo ufw allow 80/tcp
```

```bash
sudo ufw enable
```

When it asks `Proceed with operation (y|n)?`, answer `y`.
