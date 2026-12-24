# Practice: an open port

This guide is only here to test the runner. It never turns the firewall on, so the check on port 8080 has to fail.

## Steps

### Forget the firewall

```bash
sudo apt update
```

```bash
sudo apt install ufw
```

If it asks `Continue? [Y/n]`, answer `y`.

```bash
sudo ufw allow OpenSSH
```

### Never get here

```bash
true
```
