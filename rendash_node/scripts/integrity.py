"""Shared by the supervisor and the fixed Blender script. No bpy dependency."""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import uuid
import zlib


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def save(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def frames(job):
    if job["kind"] == "STILL":
        return [job["frame"]]
    return range(job["frame_start"], job["frame_end"] + 1, job["frame_step"])


def png_size(path):
    # Validate chunk boundaries and CRCs without allocating an image-sized buffer.
    with path.open("rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("Not a PNG")
        dimensions = None
        data = False
        while True:
            header = f.read(8)
            if len(header) != 8:
                raise ValueError("Truncated PNG")
            left, tag = struct.unpack(">I4s", header)
            if tag == b"IHDR":
                if dimensions or left != 13:
                    raise ValueError("Invalid PNG header")
            elif not dimensions:
                raise ValueError("Missing PNG header")
            if tag == b"IDAT" and left:
                data = True
            if tag == b"IEND" and (left or not data):
                raise ValueError("Invalid PNG trailer")
            crc = zlib.crc32(tag)
            while left:
                chunk = f.read(min(left, 1048576))
                if not chunk:
                    raise ValueError("Truncated PNG data")
                if tag == b"IHDR":
                    if len(chunk) != 13:
                        raise ValueError("Truncated PNG header")
                    dimensions = struct.unpack(">II", chunk[:8])
                    if min(dimensions) < 1:
                        raise ValueError("Invalid PNG dimensions")
                crc = zlib.crc32(chunk, crc)
                left -= len(chunk)
            if f.read(4) != struct.pack(">I", crc):
                raise ValueError("Invalid PNG checksum")
            if tag == b"IEND":
                if f.read(1):
                    raise ValueError("Data after PNG trailer")
                return dimensions


def receipt(directory, frame):
    return directory / "frames" / ("%06d.json" % frame)


def inspect(directory, output, job, frame, quarantine=False):
    record = receipt(directory, frame)
    if not record.exists():
        return None
    meta = json.loads(record.read_text(encoding="utf8"))
    name = meta["name"]
    if (not re.fullmatch("frame_%06d" % frame + r"\.[a-zA-Z0-9]{1,10}", name)
            or meta["job"] != job["id"] or not meta["format"] or min(meta["dimensions"]) < 1):
        raise ValueError("Invalid frame record. Restore the original job data.")
    path = output / name
    if path.is_symlink() or path.resolve().parent != output:
        raise ValueError("Remove the link at " + name)
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("Move the conflicting directory " + name)
    try:
        if not meta["size"] or path.stat().st_size != meta["size"] or digest(path) != meta["sha256"]:
            raise ValueError("Changed frame")
        if meta["format"] == "PNG" and list(png_size(path)) != meta["dimensions"]:
            raise ValueError("PNG resolution changed")
    except ValueError:
        if quarantine:
            path.rename(output / (".rendash-damaged-" + uuid.uuid4().hex + "-" + name))
        return None
    return meta


def publish(directory, output, job, frame, pending, final, fmt, dimensions):
    if pending.is_symlink() or not pending.is_file() or not pending.stat().st_size:
        raise ValueError("No completed image to publish.")
    if fmt == "PNG" and tuple(dimensions) != png_size(pending):
        raise ValueError("PNG resolution does not match the render")
    if "output_path" in job:
        marker = output / ".rendash-job"
        if marker.is_symlink() or marker.read_bytes() != job["id"].encode() or output.resolve() != output:
            raise ValueError("Restore the original output directory.")
    if final.exists() or final.is_symlink():
        raise ValueError("Move the unrecognized file " + final.name + " before retrying.")
    record = receipt(directory, frame)
    record.parent.mkdir(exist_ok=True)
    save(record, dict(job=job["id"], name=final.name, size=pending.stat().st_size,
                      sha256=digest(pending), format=fmt, dimensions=list(dimensions)))
    # Atomic publication without replacing an unrelated file that arrived mid-render.
    if os.name == "nt":
        os.rename(pending, final)
    else:
        os.link(pending, final)
        pending.unlink()


def exclusive(path):
    f = Path(path).open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if not f.tell():
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        raise
