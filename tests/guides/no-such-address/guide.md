# Practice: an address that doesn't exist

This guide is only here to test the runner. Nobody can ever own a name that ends in `.invalid`, so the download can't work. The error looks like a network failure, but the guide is to blame.

## Steps

### Install the tools

```bash
sudo apt update
```

```bash
sudo apt install curl
```

If it asks `Continue? [Y/n]`, answer `y`.

### Download something

```bash
curl -fsSL -o /tmp/page https://packages.example.invalid/key.asc
```
