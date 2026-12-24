# Caddy web server with a firewall

This guide puts a web page online from your own server. Caddy serves the page, and a firewall blocks incoming connections other than web traffic and SSH.

## Before you start

You need:

- A server running Debian 13 or Ubuntu 26.04
- A login over SSH, with a user that can use `sudo`
- Port 80 free, so no Apache or nginx already running
- SSH on its usual port, 22. If yours uses another port, don't follow the firewall step as written, or it will lock you out.

If your hosting provider has a firewall of its own, allow port 80 there too.

Run every command on the server, in one login, from top to bottom. The first `sudo` command may want your password.

## Steps

### Install the tools

Get the list of available packages up to date:

```bash
sudo apt update
```

Install the three tools this guide uses. `curl` downloads files, `gnupg` handles the key that proves Caddy's packages are genuine, and `ufw` is the firewall.

```bash
sudo apt install curl gnupg ufw
```

If it asks `Continue? [Y/n]`, answer `y`.

### Add Caddy's package source

Debian and Ubuntu have a Caddy package too, but it's years old. Caddy's own source has the current version. To update it later, run `sudo apt update`, then `sudo apt upgrade`.

Download the key that Caddy's packages are signed with:

```bash
curl -fsSL -o /tmp/caddy.key https://dl.cloudsmith.io/public/caddy/stable/gpg.key
```

Save it in the form `apt` reads:

```bash
sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg /tmp/caddy.key
```

Add the package source:

```bash
sudo curl -fsSL -o /etc/apt/sources.list.d/caddy-stable.list https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt
```

Make sure `apt` can read both files:

```bash
sudo chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
```

Update the package list again, so it includes Caddy's source:

```bash
sudo apt update
```

### Install Caddy

```bash
sudo apt install caddy
```

Caddy starts right away, and it will start by itself whenever the server does.

### Make a page

Create a folder for your site:

```bash
sudo mkdir -p /var/www/site
```

Put a page in it. Copy the whole block, including the last line:

```bash
sudo tee /var/www/site/index.html <<'EOF'
<!DOCTYPE html>
<html lang="en">
<title>My server</title>
<h1>Hello from my server</h1>
</html>
EOF
```

### Tell Caddy to serve it

Caddy's settings are in `/etc/caddy/Caddyfile`. Replace them with these, which serve your folder on port 80:

```bash
sudo tee /etc/caddy/Caddyfile <<'EOF'
:80 {
    root * /var/www/site
    file_server
}
EOF
```

Load the new settings:

```bash
sudo systemctl reload caddy
```

See if the page loads:

```bash
curl -fsS http://localhost/
```

It prints the page you made, including this line:

```text
<h1>Hello from my server</h1>
```

### Turn on the firewall

Allow SSH first. Without this, the firewall would lock you out of the server.

```bash
sudo ufw allow OpenSSH
```

Allow web traffic:

```bash
sudo ufw allow 80/tcp
```

Turn the firewall on:

```bash
sudo ufw enable
```

When it asks `Proceed with operation (y|n)?`, answer `y`.

See what's allowed:

```bash
sudo ufw status
```

It shows SSH and port 80, once for IPv4 and once for IPv6. Other incoming connections are blocked.

```text
Status: active

To                         Action      From
--                         ------      ----
OpenSSH                    ALLOW       Anywhere
80/tcp                     ALLOW       Anywhere
OpenSSH (v6)               ALLOW       Anywhere (v6)
80/tcp (v6)                ALLOW       Anywhere (v6)
```

## See your page

On your own computer, open a browser and type `http://` followed by your server's address. That's the same address you use to log in.

The page and the firewall both come back by themselves after a restart.

To change the site, edit the files in `/var/www/site`, using `sudo`. Caddy shows the new version straight away.

## Use your own domain (not tested)

With a domain, Caddy sets up HTTPS by itself. The nightly test can't cover this part, because its machines don't have a domain.

First, point your domain at the server's address, in the DNS settings where you bought the domain. Then allow HTTPS through the firewall, and through your hosting provider's too if it has one. Port 80 stays open, because Caddy uses it to send visitors to HTTPS.

```bash
sudo ufw allow 443
```

In `/etc/caddy/Caddyfile`, change `:80` to your domain:

```text
example.com {
    root * /var/www/site
    file_server
}
```

Load the new settings:

```bash
sudo systemctl reload caddy
```

Caddy gets a certificate within a minute or so, and your site opens at `https://` followed by your domain.
