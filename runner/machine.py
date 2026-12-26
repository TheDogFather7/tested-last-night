"""Blank test machines.

Each one is a QEMU virtual machine started from an official cloud image. The
image is only ever read. Everything the machine writes goes to a throwaway disk
in a folder of its own, so deleting that folder gets back to blank.

A test machine can reach the internet and nothing closer. See "The fence" below.
"""

import hashlib
import http.client
import ipaddress
import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

SYSTEMS = {
    "debian-13": {
        "folder": "https://cloud.debian.org/images/cloud/trixie/latest/",
        "image": "debian-13-genericcloud-amd64.qcow2",
        "sums": "SHA512SUMS",
        "hash": "sha512",
        "os": ("debian", "13"),
    },
    "ubuntu-26.04": {
        "folder": "https://cloud-images.ubuntu.com/releases/resolute/release/",
        "image": "ubuntu-26.04-server-cloudimg-amd64.img",
        "sums": "SHA256SUMS",
        "hash": "sha256",
        "os": ("ubuntu", "26.04"),
    },
}

USER = "reader"
ADDRESS = "10.0.2.15"  # QEMU gives every machine this one. It only means something inside QEMU
OVERLAY = "throwaway.qcow2"


class MachineError(Exception):
    """The test machine itself failed. That's an outage, not a broken guide."""


# --- Images -----------------------------------------------------------------


def published_sum(sums_text, image):
    """Find an image's checksum in a SHA256SUMS or SHA512SUMS file."""
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == image:
            return parts[0].lower()
    raise MachineError(f"no published checksum for {image}")


def file_sum(path, kind):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, kind).hexdigest()


def fetch_image(system, folder, timeout=600):
    """Download a system's image and check it. Returns its path and checksum."""
    end = time.monotonic() + timeout
    spec = SYSTEMS[system]
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o711)  # QEMU runs as another user, and has to get to the image
    path = folder / spec["image"]
    try:
        with urllib.request.urlopen(spec["folder"] + spec["sums"], timeout=60) as r:
            wanted = published_sum(r.read().decode(), spec["image"])
        with urllib.request.urlopen(spec["folder"] + spec["image"], timeout=60) as r:
            with open(path, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    if time.monotonic() > end:
                        raise MachineError(f"the image download took over {timeout} seconds")
    except (OSError, http.client.HTTPException) as e:
        raise MachineError(f"image download failed: {e}") from e
    if file_sum(path, spec["hash"]) != wanted:
        path.unlink()
        raise MachineError("the image doesn't match its published checksum")
    path.chmod(0o444)
    return path, wanted


# --- Keeping private details out of public logs -----------------------------


def scrub(text):
    """Hide IP addresses and this computer's name."""

    def is_address(value):
        try:
            ipaddress.ip_address(value)
        except ValueError:
            return False
        return True

    def hide(match):
        return "[address]" if is_address(match.group(0)) else match.group(0)

    def hide_v6(match):
        # A label or a full stop can touch the address, as in "addr:fe80::1:"
        found = match.group(0)
        if not re.search(r"\d", found) or len(re.findall(r"[0-9A-Fa-f]", found)) < 4:
            return found  # Too short to be private, and "std::string" isn't an address
        for start in ("", ":"):
            for end in ("", ":"):
                middle = found[len(start):len(found) - len(end)]
                if found.startswith(start) and found.endswith(end) and is_address(middle):
                    return f"{start}[address]{end}"
        return found

    text = re.sub(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\.?\d)", hide, text)
    text = re.sub(r"[0-9A-Fa-f]*:[0-9A-Fa-f:]*:[0-9A-Fa-f]*", hide_v6, text)
    text = re.sub(r"\bip-\d+-\d+-\d+-\d+(\.[\w-]+)*", "[host]", text)
    name = socket.gethostname()
    if len(name) > 3:
        text = re.sub(re.escape(name) + r"(\.[\w-]+)*", "[host]", text, flags=re.I)
    return text


def harmless(text):
    """Stop GitHub from reading test output as one of its own commands."""
    text = re.sub(r"(^|\r)(?=\s*::)", r"\1| ", text, flags=re.M)
    return text.replace("##[", "## [")


# --- The machine ------------------------------------------------------------


def quiet(*command):
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise MachineError(f"{command[0]} failed: {e}") from e
    if done.returncode:
        raise MachineError(f"{command[0]} failed: {done.stderr.strip()}")


def free_ports(count):
    """Different free ports. They're all held at once, so none comes up twice."""
    held = [socket.socket() for _ in range(count)]
    try:
        for s in held:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in held]
    finally:
        for s in held:
            s.close()


# --- The fence --------------------------------------------------------------

# QEMU makes a test machine's connections itself, on the computer it runs on. So a test machine
# could reach every program on that computer, its private network, and the cloud's information
# service. That's why QEMU runs as a user of its own, and the firewall stops that user.
GUARD = "test-machine"
CHAIN = "TEST-MACHINE"
OFF_LIMITS = [
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
    "192.168.0.0/16", "224.0.0.0/3",
    "168.63.129.16/32",  # Azure's own service for its machines. The address looks public, but it isn't
]


def fence_rules(resolv_conf):
    """What the firewall does with a connection QEMU makes. The first rule that fits decides.

    Anything that gets past them all is on the internet.
    """
    rules = ["-m conntrack --ctstate ESTABLISHED --ctdir REPLY -j ACCEPT"]  # Answers to us, when we log in
    for server in re.findall(r"^\s*nameserver\s+(\d+(?:\.\d+){3})\s*$", resolv_conf, re.M):
        # QEMU passes on questions about names to this computer's own name server
        rules += [f"-d {server}/32 -p {kind} --dport 53 -j ACCEPT" for kind in ("udp", "tcp")]
    rules.append("-o lo -j REJECT")  # This computer, whichever of its addresses is used
    return [rule.split() for rule in rules + [f"-d {net} -j REJECT" for net in OFF_LIMITS]]


def put_up_fence():
    """Make sure QEMU's user exists and can only reach the internet. Raises MachineError if that can't be done."""
    def succeeds(*command):
        try:
            return subprocess.run(command, capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.TimeoutExpired) as e:
            raise MachineError(f"{command[0]} failed: {e}") from e

    root = ("sudo", "-n")
    if not succeeds("id", "-u", GUARD):
        quiet(*root, "useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", GUARD)
    # The last thing added is the link from OUTPUT, so if that's there, everything is
    link = ("OUTPUT", "-m", "owner", "--uid-owner", GUARD, "-j")
    if not succeeds(*root, "iptables", "-w", "-C", *link, CHAIN):
        succeeds(*root, "iptables", "-w", "-N", CHAIN)
        quiet(*root, "iptables", "-w", "-F", CHAIN)
        for rule in fence_rules(Path("/etc/resolv.conf").read_text()):
            quiet(*root, "iptables", "-w", "-A", CHAIN, *rule)
        quiet(*root, "iptables", "-w", "-I", *link, CHAIN)
    # GitHub's machines have no IPv6 to the internet, so it could only lead somewhere closer
    if not succeeds(*root, "ip6tables", "-w", "-C", *link, "REJECT"):
        quiet(*root, "ip6tables", "-w", "-I", *link, "REJECT")


def user_data(login_key, host_key, host_key_public):
    """The cloud-init file: one user with a throwaway key, and a known host key."""
    private = "\n".join("    " + line for line in host_key.strip().splitlines())
    return f"""#cloud-config
users:
  - name: {USER}
    shell: /bin/bash
    lock_passwd: true
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    ssh_authorized_keys:
      - {login_key.strip()}
ssh_pwauth: false
ssh_keys:
  ed25519_private: |
{private}
  ed25519_public: {host_key_public.strip()}
"""


class Machine:
    """One blank machine. Use it in a `with` block, so it's always deleted.

    `ports` are the machine's ports to test from outside. QEMU has to know them
    before it starts. Afterwards, `outside` says where each one can be reached.
    """

    def __init__(self, image, ports=(), memory_mb=2048, cpus=2, disk="20G"):
        self.image = Path(image).resolve()
        self.memory_mb, self.cpus, self.disk = memory_mb, cpus, disk
        self.folder = None
        self.process = None
        self.port = None
        self.ports = sorted({22, *ports})
        self.outside = {}

    def __enter__(self):
        try:
            self.start()
        except BaseException:
            self.delete()
            raise
        return self

    def __exit__(self, *_):
        self.delete()

    def start(self):
        if not os.access("/dev/kvm", os.R_OK | os.W_OK):
            raise MachineError("hardware virtualization isn't available here")
        put_up_fence()
        self.folder = Path(tempfile.mkdtemp(prefix="blank-machine-"))
        f = self.folder
        f.chmod(0o711)  # QEMU's user can open the files made for it below. The login key stays closed to it
        quiet("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "throwaway", "-f", str(f / "login"))
        quiet("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "throwaway", "-f", str(f / "host"))
        (f / "user-data").write_text(
            user_data(
                (f / "login.pub").read_text(),
                (f / "host").read_text(),
                (f / "host.pub").read_text(),
            )
        )
        (f / "meta-data").write_text(f"instance-id: {f.name}\nlocal-hostname: blank\n")
        quiet("cloud-localds", str(f / "seed.iso"), str(f / "user-data"), str(f / "meta-data"))
        quiet(
            "qemu-img", "create", "-q", "-f", "qcow2",
            "-b", str(self.image), "-F", "qcow2", str(f / OVERLAY), self.disk,
        )
        (f / "console.log").touch()
        for name in (OVERLAY, "console.log"):
            (f / name).chmod(0o666)
        self.outside = dict(zip(self.ports, free_ports(len(self.ports))))
        self.port = self.outside[22]
        forwards = "".join(f",hostfwd=tcp:127.0.0.1:{here}-:{there}" for there, here in self.outside.items())
        kind, key = (f / "host.pub").read_text().split()[:2]
        (f / "known_hosts").write_text(f"[127.0.0.1]:{self.port} {kind} {key}\n")
        with open(f / "qemu.log", "wb") as log:
            self.process = subprocess.Popen(
                [
                    "sudo", "-n", "-u", GUARD, "--", "qemu-system-x86_64",
                    "-machine", "q35,accel=kvm",
                    "-cpu", "host",
                    "-smp", str(self.cpus),
                    "-m", str(self.memory_mb),
                    "-display", "none",
                    "-monitor", "none",
                    "-serial", f"file:{f / 'console.log'}",
                    "-drive", f"file={f / OVERLAY},if=virtio,format=qcow2",
                    "-drive", f"file={f / 'seed.iso'},if=virtio,format=raw,readonly=on",
                    "-netdev", f"user,id=net0{forwards}",
                    "-device", "virtio-net-pci,netdev=net0",
                    "-device", "virtio-rng-pci",
                ],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            )

    def login(self, *options):
        """The SSH command that logs in to this machine and no other."""
        f = self.folder
        return [
            "ssh", "-F", "/dev/null", "-p", str(self.port), "-i", str(f / "login"),
            "-o", "IdentitiesOnly=yes",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={f / 'known_hosts'}",
            "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "HostKeyAlgorithms=ssh-ed25519",
            "-o", "ConnectTimeout=5",
            "-o", "LogLevel=ERROR",
            *options, f"{USER}@127.0.0.1",
        ]

    def run(self, command, timeout=60):
        """Run a command in a login of its own. Returns the finished process."""
        return subprocess.run(
            [*self.login(), command],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    def boot_id(self):
        """The id Linux gives each start, or None if the login doesn't work yet."""
        try:
            done = self.run("cat /proc/sys/kernel/random/boot_id", timeout=20)
        except subprocess.TimeoutExpired:
            return None
        return done.stdout.strip() or None if done.returncode == 0 else None

    def wait_for_login(self, not_boot=None, timeout=300):
        """Wait until a login works, and return the boot id.

        With `not_boot`, keep waiting while the machine still reports that boot,
        because it can answer for a moment before it goes down.
        """
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.process.poll() is not None:
                raise MachineError(f"the machine stopped by itself, code {self.process.returncode}")
            boot = self.boot_id()
            if boot and boot != not_boot:
                return boot
            time.sleep(1)
        raise MachineError(f"no login within {timeout} seconds")

    def wait_for_setup(self, timeout=300):
        """Wait until the system's own first-boot setup is finished."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                done = self.run("sudo cloud-init status --wait --long", timeout=end - time.monotonic())
            except subprocess.TimeoutExpired:
                break
            if done.returncode in (0, 2):  # 2 means finished with a warning
                return
            if done.returncode != 255:  # 255 is SSH itself. Setup can restart it, so try again
                raise MachineError(f"first-boot setup failed: {done.stdout.strip()}")
            time.sleep(1)
        raise MachineError(f"first-boot setup didn't finish within {timeout} seconds")

    def wait_for_services(self, timeout=180):
        """Wait until everything that starts with the system has started. Returns how that went."""
        try:
            done = self.run("systemctl is-system-running --wait", timeout=timeout)
        except subprocess.TimeoutExpired:
            return "still starting"
        return done.stdout.strip() or "unknown"

    def failed_services(self):
        """The services that stopped with an error or keep starting over."""
        done = self.run("systemctl list-units --type=service --state=failed,auto-restart --plain --no-legend --no-pager")
        return [line.split()[0] for line in done.stdout.splitlines() if line.strip()]

    def service_log(self, name):
        """What the server's own log says about a service, from the last start or reload that failed."""
        log = self.run(f"sudo journalctl -b -u {shlex.quote(name)} -n 50 --no-pager -o cat").stdout.strip()
        # systemd may already be starting it again, so the last start isn't always the one that failed
        failures = (f"{name}: Failed with result", f"Failed to start {name}", f"Reload failed for {name}")
        failed = max(log.rfind(said) for said in failures)
        if failed == -1:
            return log
        return log[max(log.rfind(f"\n{doing} {name}", 0, failed) for doing in ("Starting", "Reloading")) + 1:]

    def hold_updates(self, timeout=600):
        """Keep the system from looking for updates by itself during a guide.

        It does that at a random time, and apt stops if it finds its lock taken. If an
        update is already going, let it finish.
        """
        done = self.run("sudo systemctl stop apt-daily.timer apt-daily-upgrade.timer")
        if done.returncode:
            raise MachineError(f"can't hold the system's own updates: {done.stderr.strip()}")
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            states = self.run("systemctl is-active apt-daily.service apt-daily-upgrade.service").stdout.split()
            if len(states) == 2 and not {"active", "activating", "deactivating"} & set(states):
                return
            time.sleep(2)
        raise MachineError(f"the system's own updates didn't finish within {timeout} seconds")

    def restart(self, timeout=300):
        """Restart from the inside, wait for a new boot, and return its id."""
        before = self.boot_id()
        if not before:
            raise MachineError("no login before the restart")
        try:
            self.run("sudo systemctl reboot", timeout=30)
        except subprocess.TimeoutExpired:
            pass  # The connection can hang as the machine goes down
        return self.wait_for_login(not_boot=before, timeout=timeout)

    def console(self, lines=60):
        """The end of the machine's own console, and anything QEMU complained about."""
        out = []
        for name in ("qemu.log", "console.log"):
            path = self.folder / name if self.folder else None
            if path and path.exists():
                text = path.read_text(errors="replace")
                out += [f"--- {name}"] + text.splitlines()[-lines:]
        return "\n".join("| " + line for line in harmless(scrub("\n".join(out))).splitlines())

    @property
    def gone(self):
        """True once nothing is running and nothing is on the disk."""
        stopped = self.process is None or self.process.poll() is not None
        return stopped and (self.folder is None or not self.folder.exists())

    def signal(self, name):
        """Send QEMU a signal. It belongs to another user, so only root can."""
        subprocess.run(
            ["sudo", "-n", "pkill", f"-{name}", "-u", GUARD, "-f", self.folder.name], capture_output=True, timeout=60,
        )

    def delete(self):
        """Stop the machine and delete everything it wrote. Safe to call twice."""
        if self.process and self.process.poll() is None:
            self.signal("TERM")
            try:
                self.process.wait(20)
            except subprocess.TimeoutExpired:
                self.signal("KILL")
                self.process.wait(20)
        if self.folder and self.folder.exists():
            shutil.rmtree(self.folder)


def leftovers():
    """Look for test machines still running, or their files, on this computer."""
    found = []
    for path in Path("/proc").glob("[0-9]*/comm"):
        try:
            if path.read_text().startswith("qemu-system"):
                found.append("a virtual machine is still running")
        except OSError:
            pass  # That process ended while we were looking
    for path in Path(tempfile.gettempdir()).glob("blank-machine-*"):
        found.append(f"{path.name} is still on the disk")
    return found
