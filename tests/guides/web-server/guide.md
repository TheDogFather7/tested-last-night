# Practice: a web server

This guide is only here for testing. It puts a web page online, with the Caddy that Debian and Ubuntu package themselves.

## Steps

### Install Caddy

Get the list of available packages up to date:

```bash
sudo apt update
```

Install the web server:

```bash
sudo apt install caddy
```

When it asks `Continue? [Y/n]`, answer `y`.

### Install the tools

`curl` downloads files, `nc` tests ports, and `ufw` is the firewall.

```bash
sudo apt install curl netcat-openbsd ufw
```

If it asks `Continue? [Y/n]`, answer `y`.

### Get a file to share

Debian publishes its release notes as plain text, so they make a good example:

```bash
curl -fsSL -o /tmp/release-notes.txt https://www.debian.org/releases/stable/release-notes.en.txt
```

### Make a page

Create a folder for your site:

```bash
sudo mkdir -p /srv/site
```

Put the file in it:

```bash
sudo cp /tmp/release-notes.txt /srv/site/release-notes.txt
```

Then add a page. Copy the whole block, including the last line:

```bash
sudo tee /srv/site/index.html <<'EOF'
<!DOCTYPE html>
<html lang="en">
<title>My server</title>
<h1>Hello from my server</h1>
<a href="release-notes.txt">What's new in Debian</a>
</html>
EOF
```

### Tell Caddy to serve it

Replace Caddy's settings with these, which serve your folder on port 80 and compress what they send:

```bash
sudo tee /etc/caddy/Caddyfile <<'EOF'
:80 {
    root * /srv/site
    encode gzip
    file_server
}
EOF
```

Load the new settings:

```bash
sudo systemctl reload caddy
```

See if the port is open:

```bash
nc -z localhost 80
```

### Let visitors in

Allow web traffic through the firewall:

```bash
sudo ufw allow 80/tcp
```

### Turn on the firewall

Allow SSH first. Without this, the firewall would lock you out of the server.

```bash
sudo ufw allow OpenSSH
```

Turn the firewall on:

```bash
sudo ufw enable
```

When it asks `Proceed with operation (y|n)?`, answer `y`.
