# Practice: gone after a restart

This guide is only here to test the runner. Its page loads until the server restarts, and then it's gone.

## Steps

### Put a page online

```bash
echo "It's working!" > ~/index.html
```

```bash
sudo systemd-run --unit=practice python3 -m http.server 80 --directory /home/reader
```

```bash
sleep 3
```
