"""Node-owned render locations and per-submission directories."""
import hashlib
import os
import ntpath
import re
import stat
import tempfile
from pathlib import Path, PureWindowsPath


class OutputError(ValueError):
    pass


def locations(config):
    default = Path(config.data_dir).resolve() / "Renders"
    result = {"default": {"id": "default", "label": "Default render folder", "path": str(default)}}
    for raw in config.output_folders:
        path = Path(raw)
        key = hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()[:24]
        result[key] = {"id": key, "label": path.name or str(path), "path": str(path)}
    return result


def reserved_name(name):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def subfolders(value):
    if not isinstance(value, str) or len(value) > 240:
        raise OutputError("Use a relative project folder of up to 240 characters.")
    if value == "":
        return []
    parts = value.replace("\\", "/").split("/")
    for part in parts:
        if (not part or part.endswith((" ", ".")) or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or reserved_name(part) or re.fullmatch(r"Render [0-9]+", part, re.I)):
            raise OutputError("Enter a relative project folder such as Film A/Shot 010. Remove empty segments, reserved names and Windows special characters.")
    return parts


def check_directory(path):
    # Include Windows junctions and other reparse points on Python 3.10+.
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OutputError(f"Choose another output folder. {path} is a link or junction.")
    if not stat.S_ISDIR(info.st_mode):
        raise OutputError(f"Choose another output folder. {path} is not a directory.")


def output_parent(config, key, relative, *, create=False):
    roots = locations(config)
    if not isinstance(key, str) or key not in roots:
        raise OutputError("The saved output location is unavailable. Choose another folder under Save on render PC, or add it again in Windows Setup.")
    root = Path(roots[key]["path"])
    parts = subfolders(relative)
    path = root
    try:
        if key == "default":
            root.mkdir(exist_ok=True)
        check_directory(root)
        if root.resolve() != root:
            raise OutputError(f"The output location has moved or contains a link. Select its actual folder in Windows Setup: {root}")
        jobs = (Path(config.data_dir) / "jobs").resolve()
        parent = root.joinpath(*parts)
        if parent.is_relative_to(jobs) or jobs.is_relative_to(parent):
            raise OutputError("Choose a dedicated output folder outside the node's job storage.")
        existing = root
        for part in parts:
            path = path / part
            if create:
                path.mkdir(exist_ok=True)
            try:
                check_directory(path)
            except FileNotFoundError:
                if create:
                    raise
                break
            existing = path
        with tempfile.TemporaryFile(dir=existing) as probe:
            probe.write(b"R")
            probe.flush()
        return parent
    except OSError as exc:
        raise OutputError(f"Cannot write to {path}. Reconnect the drive, check free space and write access, or choose another output folder.") from exc


def reserve(config, key, relative, job_id):
    parent = output_parent(config, key, relative, create=True)
    # mkdir is exclusive, including when two nodes use the same output location.
    try:
        for number in range(1, 1000000):
            path = parent / f"Render {number:03d}"
            try:
                path.mkdir()
            except FileExistsError:
                continue
            (path / ".rendash-job").write_text(job_id, encoding="ascii")
            return path
    except OSError as exc:
        raise OutputError(f"Cannot create a render folder in {parent}. Check free space and write access, or choose another output folder.") from exc
    raise OutputError("This project folder is full. Choose another output folder.")
