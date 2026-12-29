"""Build reproducible install archives without third-party dependencies."""
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
VERSION = "0.4.1"
NODE_VERSION = "0.4.1"


def build(name, files):
    path = DIST / name
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for source, target in sorted(files, key=lambda item: item[1]):
            info = zipfile.ZipInfo(target, date_time=(2026, 10, 18, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            data = source.read_bytes()
            if source.suffix == ".cmd":
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            archive.writestr(info, data)
    print(path)
    return path


def sources(folder, prefix):
    return [(p, prefix + p.relative_to(folder).as_posix()) for p in folder.rglob("*.py") if "__pycache__" not in p.parts]


def main():
    DIST.mkdir(exist_ok=True)
    if (ROOT/"addon/rendash/scripts/media.py").read_bytes() != (ROOT/"rendash_node/scripts/media.py").read_bytes():
        raise RuntimeError("Client and renderer must use the same media range checks.")
    addon = sources(ROOT / "addon/rendash", "rendash/")
    addon.append((ROOT / "addon/rendash/rendash-mark.png", "rendash/rendash-mark.png"))
    addon.append((ROOT / "LICENSE", "rendash/LICENSE"))
    outputs = [build(f"rendash-addon-{VERSION}.zip", addon)]
    node = sources(ROOT / "rendash_node", "Rendash-Node/rendash_node/")
    for icon in ("rendash.ico", "rendash-tray.ico"):
        node.append((ROOT / "rendash_node" / icon, "Rendash-Node/rendash_node/" + icon))
    node += [(ROOT / "README.md", "Rendash-Node/README.md"),
             (ROOT / "LICENSE", "Rendash-Node/LICENSE")]
    node.append((ROOT / "tools/windows/Rendash.exe", "Rendash-Node/Rendash.exe"))
    public_docs = ("API.md", "VALIDATION.md", "UPGRADE.md")
    node += [(ROOT / "docs" / name, "Rendash-Node/docs/" + name) for name in public_docs]
    for name in ("remote-render-demo.jpg", "orbit-results.jpg", "orbit-progress.jpg",
                 "orbit-recovery.jpg", "rendash-tray.png"):
        node.append((ROOT / "docs/images" / name, "Rendash-Node/docs/images/" + name))
    outputs.append(build(f"rendash-node-{NODE_VERSION}.zip", node))
    (DIST / "SHA256SUMS.txt").write_text("".join(hashlib.sha256(p.read_bytes()).hexdigest() + "  " + p.name + "\n" for p in outputs))


if __name__ == "__main__":
    main()
