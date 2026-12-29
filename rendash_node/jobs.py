from contextlib import contextmanager
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .config import atomic_json
from .recovery import JobError, Recovery
from .scripts.integrity import digest, exclusive, frames, inspect
from .outputs import OutputError, check_directory, locations, reserve, subfolders

CHUNK_BYTES = 4 * 1024 * 1024
TERMINAL = {"Completed", "Failed", "Cancelled"}
JOB_ID = re.compile(r"^[0-9a-f]{32}$")


def now():
    return datetime.now(timezone.utc).isoformat()


def validate_options(body):
    if not isinstance(body, dict):
        raise JobError("Expected a JSON object.")
    name = body.get("name", "Untitled")
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise JobError("Name must contain 1-120 characters.")
    kind = body.get("kind", "STILL")
    device = body.get("device", "PROJECT")
    if kind not in ("STILL", "ANIMATION") or device not in ("PROJECT", "GPU", "CPU"):
        raise JobError("Invalid render kind or device.")
    values = {"name": name.strip(), "kind": kind, "device": device}
    for key, default in (("frame", 1), ("frame_start", 1), ("frame_end", 250), ("frame_step", 1)):
        value = body.get(key, default)
        if type(value) is not int or not (-1048574 <= value <= 1048574):
            raise JobError("Invalid " + key)
        values[key] = value
    if values["frame_step"] < 1 or values["frame_end"] < values["frame_start"]:
        raise JobError("Invalid animation frame range.")
    if (values["frame_end"] - values["frame_start"]) // values["frame_step"] + 1 > 100000:
        raise JobError("Animation is limited to 100,000 frames per job.")
    return values


class JobStore(Recovery):
    def __init__(self, config):
        self.config = config
        self.root = Path(config.data_dir).resolve() / "jobs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.changed = threading.Event()
        self.stopping = threading.Event()
        self.upload_slots = threading.BoundedSemaphore(2)
        self.jobs = {}
        self.uploading = set()
        self.process = None
        self.worker = None
        self.checking = set()
        self.by_content = {}
        self.cancel_file = self.root.parent / "cancelled-requests.json"
        self.cancelled_requests = (json.loads(self.cancel_file.read_text()) if self.cancel_file.exists() else {})
        identity = self.root.parent / "node-id.json"
        if not identity.exists():
            atomic_json(identity, {"id": uuid.uuid4().hex})
        self.node_id = json.loads(identity.read_text())["id"]
        for directory in sorted(self.root.iterdir()):
            if directory.is_symlink() or directory.resolve().parent != self.root or not directory.is_dir() or not JOB_ID.fullmatch(directory.name):
                continue
            try:
                job = json.loads((directory / "job.json").read_text(encoding="utf-8"))
                if job["id"] != directory.name:
                    continue
                self.jobs[job["id"]] = job
                if job.get("snapshot_id") and job.get("snapshot_owner")==job["id"]:
                    self.by_content.setdefault(job["content_sha256"],set()).add(job["id"])
                try:
                    self.restore(job, directory)
                except (OSError, ValueError, KeyError) as exc:
                    self.update(job["id"], status="Failed", error=str(exc), detail="Recovery needs attention")
            except (OSError, ValueError, KeyError):
                continue

    def directory(self, job_id):
        if not isinstance(job_id,str) or not JOB_ID.fullmatch(job_id):
            raise JobError("Job not found.", 404)
        directory = self.root / job_id
        if directory.is_symlink() or directory.resolve().parent != self.root:
            raise JobError("Invalid job directory.", 403)
        return directory

    def get(self, job_id):
        with self.lock:
            if job_id not in self.jobs:
                raise JobError("Job not found.", 404)
            return dict(self.jobs[job_id])

    def list(self):
        with self.lock:
            return [dict(j) for j in sorted(self.jobs.values(), key=lambda j: j["created_at"], reverse=True)]

    def update(self, job_id, **values):
        with self.lock:
            job = self.jobs[job_id]
            # A late subprocess event must never undo cancellation.
            if job["status"] == "Cancelled" and values.get("status", "Cancelled") != "Cancelled":
                return
            updated = {**job, **values, "updated_at": now()}
            atomic_json(self.directory(job_id) / "job.json", updated)
            job.update(updated)

    @staticmethod
    def frame_count(job):
        if job["kind"] == "STILL":
            return 1
        return len(range(job["frame_start"], job["frame_end"] + 1, job["frame_step"]))

    def create(self, body):
        options = validate_options(body)
        with self.lock:
            self.require_running()
            if "request_id" in body:
                rid = body["request_id"]
                if not isinstance(rid,str) or not JOB_ID.fullmatch(rid):
                    raise JobError("Invalid request ID.")
                if rid in self.cancelled_requests:
                    raise JobError("This request was cancelled.",409)
                signature = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                for existing in self.jobs.values():
                    if existing.get("request_id") == rid:
                        if existing["request_hash"] != signature:
                            raise JobError("Request ID already used with different settings.",409)
                        return dict(existing)
                options.update(request_id=rid, request_hash=signature)
            if "package_sha256" in body or "package_size" in body:
                size, checksum = body.get("package_size"), body.get("package_sha256")
                if (type(size) != int or not 0 < size <= self.config.max_upload_bytes or
                        not isinstance(checksum, str) or not re.fullmatch("[a-f0-9]{64}",checksum)):
                    raise JobError("Invalid package size or digest.")
                options.update(package_sha256=checksum, package_size=size)
            if "snapshot_id" in body:
                if "package_sha256" in options:
                    raise JobError("Choose an existing snapshot or a new upload.")
                source = self.snapshot(body["snapshot_id"])
                if not (self.directory(source["id"]) / "project.blend").is_file():
                    raise JobError("Snapshot missing. Use Submit Render to upload again.",409)
                options.update(snapshot_id=source["snapshot_id"], snapshot_owner=source["id"],
                               content_sha256=source["content_sha256"])
            if len(self.jobs) >= self.config.max_jobs:
                raise JobError("Job storage limit reached. Back up completed jobs before cleanup. Keep all snapshot owners and task-local outputs.", 409)
            if shutil.disk_usage(self.root).free < 1024**2:
                raise JobError("Free space in the node task folder and retry.",507)
            job_id = uuid.uuid4().hex
            directory = self.directory(job_id)
            if "output_location" in body or "output_subfolder" in body:
                key, relative = body.get("output_location", "default"), body.get("output_subfolder", "")
                path = reserve(self.config, key, relative, job_id)
                options.update(output_location=key, output_subfolder=relative, output_path=str(path))
            directory.mkdir()
            if "output_path" not in options:
                (directory / "output").mkdir()
            options["id"] = job_id
            options["gpu_backend"] = self.config.gpu_backend
            atomic_json(directory / "options.json", options)
            self.jobs[job_id] = {
                "id": job_id, **options, "status": "Preparing", "progress": 0.0,
                "saved_frames": 0, "total_frames": self.frame_count(options),
                "detail": "Waiting for project upload", "created_at": now(), "updated_at": now(),
                "committed": False, "uploaded": "snapshot_id" in options, "recovery_version": 1, "error": "", "devices": [],
            }
            try:
                self.update(job_id, detail="Project verified · No upload needed" if "snapshot_id" in options else "Waiting for project upload")
            except OSError:
                del self.jobs[job_id]
                raise
            return self.get(job_id)

    @contextmanager
    def upload_slot(self, job_id):
        with self.lock:
            self.require_running()
            job = self.get(job_id)
            if job["status"] != "Preparing" or job["committed"] or job.get("snapshot_id"):
                raise JobError("This job cannot accept an upload.", 409)
            if job_id in self.uploading or not self.upload_slots.acquire(blocking=False):
                raise JobError("Upload in progress. Retry shortly.", 503)
            self.uploading.add(job_id)
        try:
            yield job
        finally:
            with self.lock:
                self.uploading.discard(job_id)
                self.upload_slots.release()
                if self.jobs[job_id]["status"] == "Cancelled":
                    (self.directory(job_id) / "chunks.part").unlink(missing_ok=True)

    def receive_chunk(self, job_id, stream, size, offset, total, digest, chunk_digest):
        if not 0 < total <= self.config.max_upload_bytes:
            raise JobError("Project exceeds the node upload limit.", 413)
        if offset < 0 or offset >= total or offset % CHUNK_BYTES or size != min(CHUNK_BYTES, total - offset):
            raise JobError("Invalid upload chunk range.")
        if not all(re.fullmatch(r"[a-f0-9]{64}", v) for v in (digest, chunk_digest)):
            raise JobError("Upload checksums are required.")
        with self.upload_slot(job_id) as job:
            directory = self.directory(job_id)
            part = directory / "chunks.part"
            if job.get("package_sha256",digest) != digest or job.get("package_size",total) != total:
                raise JobError("Different package. Cancel and submit the correct version.",409)
            if "upload_sha256" not in job:
                if offset or job["uploaded"]:
                    raise JobError("Upload must start at the first chunk.", 409)
                if shutil.disk_usage(directory).free < total + min(total * 2, self.config.max_project_bytes) + 100 * 1024 ** 2:
                    raise JobError("Free space on the node's Task storage drive and click Retry now.", 507)
                self.update(job_id, upload_sha256=digest, upload_total=total, upload_offset=0)
            elif (job["upload_sha256"], job["upload_total"]) != (digest, total):
                raise JobError("The upload package changed. Submit a new job.", 409)
            confirmed = job.get("upload_offset", 0)
            if offset > confirmed:
                raise JobError("A previous upload chunk is missing.", 409)
            block = stream.read(size)
            if len(block) != size:
                raise JobError("Incomplete upload chunk. Reconnect to continue.",408)
            if hashlib.sha256(block).hexdigest() != chunk_digest:
                raise JobError("Damaged upload chunk. Check the local package and retry.",422)
            if offset == confirmed:
                if part.is_symlink() or (confirmed and (not part.exists() or part.stat().st_size < confirmed)):
                    raise JobError("Missing upload bytes. Cancel and submit again.",409)
                with part.open("r+b" if confirmed else "wb") as f:
                    f.seek(confirmed)
                    f.write(block)
                    f.truncate()
                    f.flush()
                    os.fsync(f.fileno())
                confirmed += size
                self.update(job_id, upload_offset=confirmed, detail="Receiving project")
            return {"offset": confirmed}

    def finish_chunks(self, job_id):
        with self.upload_slot(job_id) as job:
            if job["uploaded"]:
                return job
            if not job.get("upload_total") or job["upload_offset"] != job["upload_total"]:
                raise JobError("Finish uploading all chunks before verification.", 409)
            directory = self.directory(job_id)
            part, target = directory / "chunks.part", directory / "project.zip"
            digest = hashlib.sha256()
            source = part if part.exists() else target  # Recover a rename interrupted before metadata was saved.
            with source.open("rb") as f:
                for block in iter(lambda: f.read(1024 * 1024), b""):
                    digest.update(block)
            if digest.hexdigest() != job["upload_sha256"]:
                raise JobError("Project checksum mismatch. Submit the project again.", 422)
            with self.lock:
                if self.jobs[job_id]["status"] == "Cancelled":
                    raise JobError("Job was cancelled.", 409)
                if source == part:
                    os.replace(part, target)
                self.update(job_id, uploaded=True, detail="Uploaded; waiting for submission")
                return self.get(job_id)

    def receive(self, job_id, stream, size, expected_hash):
        if size <= 0 or size > self.config.max_upload_bytes:
            raise JobError("Upload exceeds the configured size limit.", 413)
        if not re.fullmatch(r"[a-f0-9]{64}", expected_hash):
            raise JobError("A SHA-256 checksum is required.")
        with self.lock:
            self.require_running()
            job = self.get(job_id)
            if job.get("package_sha256",expected_hash) != expected_hash or job.get("package_size",size) != size or job["uploaded"]:
                raise JobError("Unexpected package. Check the original job.",409)
            if job["status"] != "Preparing" or job["committed"] or job_id in self.uploading or "upload_sha256" in job:
                raise JobError("This job cannot accept an upload.", 409)
            if not self.upload_slots.acquire(blocking=False):
                raise JobError("Two uploads are already in progress. Try again shortly.", 503)
            self.uploading.add(job_id)
        directory = self.directory(job_id)
        part = directory / "upload.part"
        try:
            if shutil.disk_usage(directory).free < size + min(size * 2, self.config.max_project_bytes) + 100 * 1024 ** 2:
                raise JobError("The render node is low on disk space. Free space in its Task storage drive and submit again.", 507)
            digest = hashlib.sha256()
            with part.open("wb") as f:
                left = size
                while left:
                    block = stream.read(min(left, 1024 * 1024))
                    if not block:
                        raise JobError("Upload disconnected before completion.")
                    f.write(block)
                    digest.update(block)
                    left -= len(block)
                f.flush()
                os.fsync(f.fileno())
            if digest.hexdigest() != expected_hash:
                raise JobError("Upload checksum mismatch. Upload the project again.")
            with self.lock:
                if self.get(job_id)["status"] == "Cancelled":
                    raise JobError("Job was cancelled.", 409)
                os.replace(part, directory / "project.zip")
                self.update(job_id, uploaded=True, upload_sha256=expected_hash, upload_total=size, upload_offset=size,
                            detail="Uploaded; waiting for submission")
        finally:
            part.unlink(missing_ok=True)
            with self.lock:
                self.uploading.discard(job_id)
                self.upload_slots.release()

    def commit(self, job_id):
        with self.lock:
            job = self.get(job_id)
            if job["committed"]:
                return job  # Safe retry after a lost HTTP response.
            self.require_running()
            if job["status"] != "Preparing" or not job["uploaded"] or job_id in self.uploading:
                raise JobError("Finish uploading before submitting this job.", 409)
            self.update(job_id, committed=True, status="Queued", detail="Waiting for render slot")
            self.changed.set()
            return self.get(job_id)

    def cancel_request(self, rid):
        # A late create may arrive after the user already cancelled offline.
        if not JOB_ID.fullmatch(rid):
            raise JobError("Invalid request ID.")
        with self.lock:
            for j in self.jobs.values():
                if j.get("request_id")==rid:
                    return self.cancel(j["id"])
            if rid not in self.cancelled_requests:
                if len(self.cancelled_requests)>=100000:
                    raise JobError("Cancellation storage full. Contact the node owner.",507)
                atomic_json(self.cancel_file,{**self.cancelled_requests,rid:now()})
                self.cancelled_requests[rid]=now()
            return {"status":"Cancelled"}

    def cancel(self, job_id):
        with self.lock:
            job = self.get(job_id)
            if job["status"] not in TERMINAL or (not job["committed"] and job["status"]=="Failed"):
                if job["status"] == "Rendering":
                    self.update(job_id, cancel_requested=True, detail="Stopping Blender…")
                else:
                    self.update(job_id, status="Cancelled", detail="Cancelled by user")
                    if job_id not in self.uploading:
                        (self.directory(job_id) / "chunks.part").unlink(missing_ok=True)
                        if not job["committed"]:
                            (self.directory(job_id) / "project.zip").unlink(missing_ok=True)
            self.changed.set()
            return self.get(job_id)

    def unpack(self, job_id):
        directory = self.directory(job_id)
        job = self.get(job_id)
        if job.get("snapshot_id"):
            verified = self.project(job)
            if job.get("snapshot_owner")==job_id:
                (directory / "project.zip").unlink(missing_ok=True)
            return verified
        archive_path = directory / "project.zip"
        if archive_path.is_symlink() or not archive_path.is_file():
            raise JobError("Missing project. Use Submit Render to upload again.")
        if job.get("upload_sha256") and self.file_hash(archive_path) != job["upload_sha256"]:
            raise JobError("Project checksum changed. Submit a new project.")
        try:
            with zipfile.ZipFile(directory / "project.zip") as archive:
                infos = archive.infolist()
                if len(infos) > 100002 or len({i.filename for i in infos}) != len(infos):
                    raise JobError("Package must contain only project.blend, manifest.json and unique declared assets.")
                if any(i.flag_bits & 1 or (i.external_attr >> 16) & 0o170000 not in {0, 0o100000} for i in infos):
                    raise JobError("Encrypted packages, directories and symbolic links are not supported.")
                total = sum(i.file_size for i in infos)
                if total > self.config.max_project_bytes:
                    raise JobError("Unpacked project exceeds the configured size limit.")
                if archive.getinfo("manifest.json").file_size > 32 * 1024 ** 2:
                    raise JobError("Package manifest is too large.")
                manifest = json.loads(archive.read("manifest.json"))
                if not isinstance(manifest, dict) or manifest.get("schema") not in {1, 2}:
                    raise JobError("Unsupported package format.")
                assets = manifest.get("assets", []) if manifest["schema"] == 2 else []
                if not isinstance(assets, list) or len(assets) > 100000:
                    raise JobError("Invalid resource manifest.")
                declared = {}
                for asset in assets:
                    if not isinstance(asset, dict):
                        raise JobError("Invalid resource entry.")
                    name, size, digest = asset.get("path"), asset.get("size"), asset.get("sha256")
                    if (not isinstance(name, str) or not re.fullmatch(r"assets/image[0-9]{6}/(?:frame[0-9]+|movie)\.[a-z0-9]{1,10}", name)
                            or name in declared or type(size) is not int or size < 0
                            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                        raise JobError("Invalid resource path, size or checksum.")
                    if archive.getinfo(name).file_size != size:
                        raise JobError("Resource size does not match manifest: " + name)
                    declared[name] = asset
                if {i.filename for i in infos} != {"project.blend", "manifest.json", *declared}:
                    raise JobError("Package must contain only project.blend, manifest.json and declared assets.")
                if archive.getinfo("project.blend").file_size < 12:
                    raise JobError("Project file is empty or corrupt.")
                if total + sum(x["size"] for x in self.cache()) > self.config.max_cache_bytes:
                    raise JobError("Snapshot cache full. Remove unused snapshots and click Render missing frames.")
                if shutil.disk_usage(directory).free < total + 100 * 1024 ** 2:
                    raise JobError("Not enough space to unpack the project and resources.")
                # Validate all members before publishing any files to the job.
                with tempfile.TemporaryDirectory(prefix=".extract-", dir=directory) as staging:
                    staging = Path(staging)
                    count = 0
                    for info in infos:
                        if info.filename == "manifest.json":
                            continue
                        target = staging / info.filename
                        target.parent.mkdir(parents=True, exist_ok=True)
                        digest, member_size = hashlib.sha256(), 0
                        with archive.open(info) as source, target.open("wb") as dest:
                            while True:
                                block = source.read(1024 * 1024)
                                if not block:
                                    break
                                count += len(block)
                                member_size += len(block)
                                if count > self.config.max_project_bytes:
                                    raise JobError("Project exceeded the unpacking limit.")
                                digest.update(block)
                                dest.write(block)
                        if info.filename == "project.blend":
                            project_hash = digest.hexdigest()
                        if member_size != info.file_size:
                            raise JobError("Incomplete package member: " + info.filename)
                        if info.filename in declared and digest.hexdigest() != declared[info.filename]["sha256"]:
                            raise JobError("Resource checksum mismatch: " + info.filename)
                    with (staging / "project.blend").open("rb") as project:
                        if project.read(7) != b"BLENDER":
                            raise JobError("Invalid Blender project header.")
                    if (staging / "assets").exists():
                        if (directory / "assets").exists():
                            # Interrupted publish with the original verified ZIP still present.
                            shutil.rmtree(directory / "assets")
                        os.replace(staging / "assets", directory / "assets")
                    os.replace(staging / "project.blend", directory / "project.blend")
                    self.publish_snapshot(job_id, directory, manifest, project_hash, total)
        except (zipfile.BadZipFile, ValueError, KeyError, RuntimeError, TypeError) as exc:
            raise JobError("Invalid project package: " + str(exc)) from exc
        (directory / "project.zip").unlink(missing_ok=True)
        return directory

    file_hash = staticmethod(digest)

    def output(self, job):
        if "output_path" not in job:
            path = self.directory(job["id"]) / "output"
        else:
            path = Path(job["output_path"])
            location = locations(self.config).get(job["output_location"])
            if not location:
                raise OutputError("This output location was removed. Add the original folder again in Windows Setup to access these results.")
            root = Path(location["path"])
            parent = root.joinpath(*subfolders(job["output_subfolder"]))
            if path.parent != parent or not re.fullmatch(r"Render [0-9]+", path.name):
                raise OutputError("The saved output folder no longer matches this job.")
        try:
            check_directory(path)
            if path.resolve(strict=True) != path:
                raise OutputError("The output folder contains a link or junction. Restore the original folder.")
            if "output_path" in job:
                marker = path / ".rendash-job"
                if marker.is_symlink() or marker.stat().st_size != 32 or marker.read_bytes() != job["id"].encode("ascii"):
                    raise OutputError("This output folder belongs to a different render. Restore the original folder to access this job.")
        except OSError as exc:
            raise OutputError(f"Output folder unavailable: {path}. Reconnect the drive or restore the folder.") from exc
        return path

    @staticmethod
    def result_name(job, name):
        if "output_path" not in job:
            return not name.startswith(".rendash-writing-")
        match = re.fullmatch(r"frame_(-?[0-9]+)\.[A-Za-z0-9]{1,10}", name)
        if not match:
            return False
        frame = int(match[1])
        if match[1] != f"{frame:06d}":
            return False
        if job["kind"] == "STILL":
            return frame == job["frame"]
        return frame in range(job["frame_start"], job["frame_end"] + 1, job["frame_step"])

    def files(self, job_id):
        job = self.get(job_id)
        if job["status"] not in TERMINAL:
            return []
        output = self.output(job)
        if job.get("receipts"):
            result = []
            for n in frames(job):
                item = inspect(self.directory(job_id), output, job, n)
                if item:
                    result.append({k:item[k] for k in ("name","size","sha256")})
            return result
        return [{"name": p.name, "size": p.stat().st_size, "sha256": digest(p)} for p in sorted(output.iterdir())
                if self.result_name(job, p.name) and p.is_file() and not p.is_symlink() and p.resolve().parent == output.resolve()]

    def file(self, job_id, name):
        job = self.get(job_id)
        if not name or name in {".", ".."} or "/" in name or "\\" in name or ":" in name or "\x00" in name:
            raise JobError("Invalid output filename.", 400)
        output = self.output(job)
        if not self.result_name(job, name):
            raise JobError("Output file not found.", 404)
        path = output / name
        if path.is_symlink() or path.resolve().parent != output.resolve() or not path.is_file():
            raise JobError("Output file not found.", 404)
        if self.get(job_id)["status"] not in TERMINAL:
            raise JobError("Output is still being written.", 409)
        if job.get("receipts"):
            match = re.fullmatch(r"frame_(-?[0-9]+)\.[A-Za-z0-9]+",name)
            if not match or int(match[1]) not in frames(job):
                raise JobError("Image outside the selected range.",404)
            record = inspect(self.directory(job_id),output,job,int(match[1]))
            if not record or record["name"] != name:
                raise JobError("Image changed. Verify frames before downloading.",409)
        return path

    def logs(self, job_id):
        self.get(job_id)
        path = self.directory(job_id) / "render.log"
        if not path.exists():
            return "No render log yet."
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - 256 * 1024))
            return f.read().decode("utf-8", "replace")

    def start(self):
        with self.lock:
            if self.worker and self.worker.is_alive():
                return
            self.worker = threading.Thread(target=self.run, name="rendash-render-queue", daemon=True)
            self.worker.start()

    def require_running(self):
        if self.stopping.is_set():
            raise JobError("The render node is shutting down. Restart it before submitting.", 503)

    def stop_if_idle(self):
        with self.lock:
            if self.uploading or self.checking or any(job["committed"] and job["status"] not in TERMINAL
                                     for job in self.jobs.values()):
                return False
            self.stopping.set()
            self.changed.set()
            return True

    def stop(self):
        self.stopping.set()
        self.changed.set()
        if self.worker:
            self.worker.join()

    @staticmethod
    def terminate(process):
        if process.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def renderer_lease(self, timeout=5):
        # Windows/Blender can still be closing the output file after an interrupted
        # worker exits. Never inspect or quarantine frames until we own the lock.
        deadline = time.monotonic() + timeout
        while True:
            try:
                return exclusive(self.root / "renderer.lock")
            except (PermissionError, BlockingIOError) as exc:
                if time.monotonic() >= deadline or self.stopping.wait(0.15):
                    raise JobError("Another Blender worker is still writing. Wait for it to finish, then retry.") from exc

    def run(self):
        while not self.stopping.is_set():
            with self.lock:
                queued = sorted((j for j in self.jobs.values() if j["status"] == "Queued"), key=lambda j: j["created_at"])
                job_id = queued[0]["id"] if queued else None
                if job_id:
                    self.update(job_id, status="Preparing", detail="Validating project package")
            if job_id:
                try:
                    with self.renderer_lease():
                        self.unpack(job_id)
                        if self.get(job_id)["status"] == "Cancelled":
                            continue
                        missing = self.scan(job_id, quarantine=True)
                        if not missing:
                            self.update(job_id,status="Completed",detail="All frames verified",finished_at=now())
                            continue
                        job = self.get(job_id)
                        if job.get("interruptions",0) >= 3 and missing[0] == job.get("attempt_frame"):
                            raise JobError("Repeated interruption at frame %s. Check GPU, free space and logs, then retry." % missing[0])
                        self.update(job_id, attempt_frame=missing[0], receipts=True,
                                    interruptions=job.get("interruptions",0) if missing[0]==job.get("attempt_frame") else 0)
                        atomic_json(self.directory(job_id)/"plan.json", {"missing":missing})
                    if not self.stopping.is_set():
                        self.render(job_id)
                except Exception as exc:
                    if self.get(job_id).get("cancel_requested"):
                        self.update(job_id,status="Cancelled",detail="Cancelled by user")
                    else:
                        self.update(job_id, status="Failed", error=str(exc), detail="Render failed")
            else:
                self.changed.wait(1)
                self.changed.clear()

    def render(self, job_id):
        directory = self.directory(job_id)
        script = Path(__file__).parent / "scripts" / "render.py"
        job = self.get(job_id)
        output = self.output(job)
        if not (directory/"plan.json").exists():
            missing = self.scan(job_id,quarantine=True)
            atomic_json(directory/"plan.json",{"missing":missing})
            self.update(job_id,attempt_frame=missing[0] if missing else None,receipts=True)
            job = self.get(job_id)
        project = self.directory(job["snapshot_owner"])
        command = [self.config.blender, "--background", "--factory-startup", "--disable-autoexec", "--log", "render",
                   "--python-exit-code", "20", "--python", str(script), "--", str(directory), str(output), str(project)]
        with self.lock:
            if self.get(job_id)["status"] == "Cancelled":
                return
            self.update(job_id, status="Rendering", detail="Starting Blender", started_at=now(), resumed_saved=job["saved_frames"], current_frame=job["attempt_frame"])
        # Keep stdout out of a PIPE: a full pipe can deadlock cancellation/long renders.
        with (directory / "render.log").open("wb") as log:
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                       cwd=directory, start_new_session=os.name != "nt",
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.process = process
            started = time.monotonic()
            offset = 0
            pending = ""
            error = ""
            timed_out = False
            try:
                while True:
                    with (directory / "render.log").open("rb") as reader:
                        reader.seek(offset)
                        chunk = reader.read(1024 * 1024)
                        offset += len(chunk)
                    pending += chunk.decode("utf-8", "replace")
                    lines = pending.split("\n")
                    pending = lines.pop()[-65536:]
                    updates = {}
                    for line in lines:
                        if line.startswith("RENDASH_EVENT "):
                            try:
                                event = json.loads(line[len("RENDASH_EVENT "):])
                                for field in ("progress", "detail", "devices", "engine", "blender_version", "current_frame", "saved_frames"):
                                    if field in event:
                                        updates[field] = event[field]
                                if event.get("error"):
                                    error = event["error"]
                            except (ValueError, TypeError):
                                pass
                        elif "Sample " in line or "Rendering " in line:
                            updates["detail"] = line[-200:].strip()
                    if updates:
                        self.update(job_id, **updates)
                    if process.poll() is not None and not chunk:
                        break
                    timed_out = time.monotonic() - started > self.config.render_timeout
                    if self.stopping.is_set() or self.get(job_id).get("cancel_requested") or timed_out:
                        self.terminate(process)
                    time.sleep(0.2)
            finally:
                self.terminate(process)
                process.wait(timeout=10)
                self.process = None
        job = self.get(job_id)
        total = self.frame_count(job)
        output = self.output(job)
        saved = total - len(self.scan(job_id))
        self.update(job_id, saved_frames=saved, total_frames=total, progress=saved / total)
        if job.get("cancel_requested"):
            self.update(job_id, status="Cancelled", detail="Cancelled by user", finished_at=now())
        elif self.stopping.is_set():
            self.update(job_id, status="Queued", detail="Resume after restart")
        elif timed_out:
            self.update(job_id, status="Failed", error="Render exceeded the node time limit.")
        elif process.returncode != 0:
            self.update(job_id, status="Failed", error=error or "Blender exited with code %s. See render log." % process.returncode)
        elif saved != total:
            self.update(job_id, status="Failed", detail="Output incomplete",
                        error=f"Found {saved} of {total} expected images in {output}. Check the output drive and free space, then click Render missing frames.")
        else:
            self.update(job_id, status="Completed", detail="Render complete", finished_at=now())
