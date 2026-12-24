# Practice: locked out

This guide is only here to test the runner. It turns the firewall on without allowing SSH, so the next login has to fail.

## Steps

### Turn on the firewall

```bash
sudo apt update
```

```bash
sudo apt install ufw
```

If it asks `Continue? [Y/n]`, answer `y`.

```bash
sudo ufw enable
```

When it asks `Proceed with operation (y|n)?`, answer `y`.
