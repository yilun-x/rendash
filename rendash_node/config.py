import json
import ipaddress
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

PORT = 9486


def default_root():
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Rendash"
    return Path.home() / ".rendash"


def discover_blender():
    candidates = []
    found = shutil.which("blender")
    if found:
        candidates.append(Path(found))
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES", "C:/Program Files"),
                     os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")):
            candidates.extend(Path(base).glob("Blender Foundation/Blender */blender.exe"))
    elif sys.platform == "darwin":
        candidates.append(Path("/Applications/Blender.app/Contents/MacOS/Blender"))
    def version(path):
        match = re.search(r"Blender (\d+(?:\.\d+)*)", str(path), re.IGNORECASE)
        return tuple(map(int, match[1].split("."))) if match else ()
    return str(max((p for p in candidates if p.is_file()), key=version, default=""))


def suggested_host(prefer_lan=False):
    tailscale = shutil.which("tailscale")
    if not tailscale and sys.platform == "win32":
        candidate = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Tailscale/tailscale.exe"
        if candidate.is_file():
            tailscale = str(candidate)
    if tailscale and not prefer_lan:
        try:
            output = subprocess.check_output([tailscale, "ip", "-4"], text=True, timeout=3,
                                             stderr=subprocess.DEVNULL,
                                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            address = ipaddress.IPv4Address(output.splitlines()[0].strip())
            if address in ipaddress.IPv4Network("100.64.0.0/10"):
                return str(address)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))  # Select the default interface without sending traffic.
            address = ipaddress.IPv4Address(sock.getsockname()[0])
            if any(address in ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
                return str(address)
    except OSError:
        pass
    return "127.0.0.1"


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump(value, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


@dataclass
class Config:
    blender: str
    data_dir: str
    token: str
    host: str = "127.0.0.1"
    port: int = PORT
    max_upload_bytes: int = 10 * 1024 ** 3
    max_project_bytes: int = 20 * 1024 ** 3
    max_jobs: int = 1000
    upload_timeout: int = 120
    render_timeout: int = 86400
    gpu_backend: str = "OPTIX"
    trust_lan: bool = False
    lan_host: str = ""
    allowed_networks: tuple = ("127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")

    output_folders: tuple = ()
    max_cache_bytes: int = 64 * 1024 ** 3

    def validate(self):
        if (not isinstance(self.output_folders, (list, tuple)) or len(self.output_folders) > 32 or
                any(not isinstance(p, str) or not Path(p).is_absolute() for p in self.output_folders)):
            raise ValueError("Select up to 32 absolute output folders in Windows Setup.")
        if not Path(self.blender).is_file():
            raise ValueError("Blender executable not found. Run setup and choose blender.exe.")
        if len(self.token) < 32 or any(character in self.token for character in "\r\n"):
            raise ValueError("Access token must be at least 32 characters on one line.")
        try:
            address = ipaddress.IPv4Address(self.host)
        except ValueError as exc:
            raise ValueError("Under Advanced settings, enter this PC's LAN or Tailscale IPv4 address.") from exc
        if not any(address in ipaddress.IPv4Network(net) for net in
                   ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")):
            raise ValueError("Use this PC's private LAN or Tailscale IP address under Advanced settings.")
        if not 1 <= self.port <= 65535:
            raise ValueError("Port must be between 1 and 65535.")
        if self.gpu_backend not in {"AUTO", "OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"}:
            raise ValueError("Unsupported GPU backend.")
        if min(self.max_cache_bytes, self.max_upload_bytes, self.max_project_bytes, self.max_jobs,
               self.upload_timeout, self.render_timeout) <= 0:
            raise ValueError("Limits must be positive.")
        if not Path(self.data_dir).is_absolute():
            raise ValueError("Data directory must be an absolute path.")

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        settings=asdict(self)
        if self.max_cache_bytes==64*1024**3:
            settings.pop("max_cache_bytes")
        atomic_json(path,settings)
        try:
            path.chmod(0o600)
        except OSError:
            pass

    @classmethod
    def load(cls, path, *, validate=True):
        with Path(path).open(encoding="utf-8") as f:
            config = cls(**json.load(f))
        if validate:
            config.validate()
        return config


def new_config(root=None):
    root = Path(root or default_root()).resolve()
    return Config(discover_blender(), str(root / "data"), secrets.token_urlsafe(32), gpu_backend="AUTO")


def probe(blender):
    script = Path(__file__).parent / "scripts" / "probe.py"
    result = subprocess.run(
        [blender, "--background", "--factory-startup", "--disable-autoexec",
         "--python-exit-code", "20", "--python", str(script)],
        capture_output=True, text=True, errors="replace", timeout=90,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for line in result.stdout.splitlines():
        if line.startswith("RENDASH_PROBE "):
            return json.loads(line[len("RENDASH_PROBE "):])
    raise RuntimeError("Blender detection failed: " + (result.stderr or result.stdout)[-2000:])
