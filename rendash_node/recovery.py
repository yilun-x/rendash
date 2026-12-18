"""Recovery operations for JobStore. Cache entries use the original unpacked job folder."""
import json
import re
import shutil
import uuid

from .config import atomic_json
from .scripts.integrity import digest, frames, inspect, exclusive


class JobError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Recovery:
    def restore(self, job, directory):
        key = job["id"]
        (directory / "upload.part").unlink(missing_ok=True)
        if job["status"] in {"Completed", "Failed", "Cancelled"}:
            return
        if job.get("cancel_requested"):
            self.update(key, status="Cancelled", detail="Cancelled by user")
        elif job["committed"]:
            if not job.get("recovery_version"):
                if job["status"] != "Queued":
                    self.update(key, status="Failed", error="Node restarted during legacy render. Check results before submitting again.")
                return
            if job["status"] in {"Rendering", "Preparing"}:
                marker = directory / "attempt.json"
                attempt = json.loads(marker.read_text())["frame"] if marker.exists() else job.get("attempt_frame")
                count = (job.get("interruptions", 0) if job.get("attempt_frame")==attempt else 0) + 1
                self.update(key, status="Queued", interruptions=count, attempt_frame=attempt, detail="Checking interrupted render")
        elif "upload_total" in job:
            n, total = job.get("upload_offset", 0), job["upload_total"]
            part = directory / "chunks.part"
            if not part.exists() and n == total:
                part = directory / "project.zip"
            if (not 0 <= n <= total or n != total and n % (4*1024*1024)
                    or part.is_symlink() or n and (not part.is_file() or part.stat().st_size < n)):
                raise ValueError("Upload checkpoint is incomplete. Cancel it and submit a fresh project.")
            if part.exists() and part.stat().st_size > n:
                with part.open("r+b") as f:
                    f.truncate(n)
            if job.get("uploaded") and (n != total or digest(part) != job["upload_sha256"]):
                raise ValueError("Stored project checksum changed. Cancel and submit again.")

    def snapshot(self, sid):
        if not isinstance(sid, str) or not re.fullmatch("[a-f0-9]{32}", sid):
            raise JobError("Invalid snapshot ID.")
        for job in self.jobs.values():
            if job.get("snapshot_id") == sid and job.get("snapshot_owner") == job["id"]:
                return job
        raise JobError("Snapshot unavailable. Open the original project and use Submit Render to upload it again.", 409)

    def cache(self):
        with self.lock:
            owners = [self.jobs[key] for keys in self.by_content.values() for key in sorted(keys)
                      if self.jobs[key].get("snapshot_id")]
            return [{"id": j["snapshot_id"], "name": j["name"], "size": j["snapshot_size"],
                     "sha256": j["content_sha256"], "in_use": self.in_use(j["snapshot_id"])}
                    for j in owners]

    def in_use(self, sid):
        return any(j.get("snapshot_id") == sid and (j["status"] not in {"Completed","Cancelled","Failed"}
                   or j["id"] in self.checking) for j in self.jobs.values())

    def evict(self, sid):
        with self.lock:
            owner = self.snapshot(sid)
            if self.in_use(sid):
                raise JobError("Snapshot in use. Finish or cancel dependent jobs first.", 409)
            directory = self.directory(owner["id"])
            with exclusive(self.root / "renderer.lock"):
                for j in self.jobs.values():
                    if j.get("snapshot_id") == sid:
                        self.update(j["id"], snapshot_id="", cache_removed=True)
                keys=self.by_content[owner["content_sha256"]]
                keys.discard(owner["id"])
                if not keys:
                    del self.by_content[owner["content_sha256"]]
                (directory / "project.blend").unlink(missing_ok=True)
                if (directory / "assets").is_dir():
                    shutil.rmtree(directory / "assets")
                (directory / "resources.json").unlink(missing_ok=True)
            return {"removed": True}

    def publish_snapshot(self, key, directory, manifest, project_hash, size):
        resources = {"schema":manifest["schema"], "assets":manifest.get("assets", []) if manifest["schema"]==2 else [],
                     "project_sha256":project_hash}
        atomic_json(directory / "resources.json", resources)
        # Stable across ZIP timestamps, compression and asset listing order.
        fingerprint = self.fingerprint(resources)
        with self.lock:
            self.update(key, snapshot_owner=key, snapshot_id=uuid.uuid4().hex,
                        snapshot_size=size, content_sha256=fingerprint,
                        resources_sha256=digest(directory / "resources.json"))
            self.by_content.setdefault(fingerprint,set()).add(key)

    @staticmethod
    def fingerprint(resources):
        import hashlib
        files = sorted((a["path"], a["size"], a["sha256"]) for a in resources["assets"])
        return hashlib.sha256(json.dumps([resources["project_sha256"], files],
                                         separators=(",", ":")).encode()).hexdigest()

    def project(self, job):
        with self.lock:
            owner = dict(self.snapshot(job["snapshot_id"]))
        root = self.directory(owner["id"])
        error = "Snapshot missing or changed. Use Submit Render to upload a fresh project."
        try:
            metadata = root / "resources.json"
            if metadata.is_symlink() or digest(metadata) != owner["resources_sha256"]:
                raise JobError(error, 409)
            data = json.loads(metadata.read_text(encoding="utf8"))
            if self.fingerprint(data) != job["content_sha256"]:
                raise JobError(error, 409)
            for member in [{"path":"project.blend","sha256":data["project_sha256"]}, *data["assets"]]:
                path = root / member["path"]
                if path.resolve(strict=True) != path or digest(path) != member["sha256"]:
                    raise JobError(error, 409)
        except OSError as exc:
            raise JobError(error, 409) from exc
        return root

    def scan(self, key, quarantine=False):
        job = self.get(key)
        output = self.output(job)
        directory = self.directory(key)
        missing = [n for n in frames(job) if not inspect(directory, output, job, n, quarantine)]
        saved = len(frames(job)) - len(missing)
        self.update(key, saved_frames=saved, verified_frames=saved, progress=saved / len(frames(job)),
                    missing_count=len(missing))
        return missing

    def repair(self, key, render=False):
        with self.lock:
            self.require_running()
            job = self.get(key)
            if (key in self.checking or job["status"] not in {"Failed","Completed","Cancelled"}
                    or not job.get("recovery_version") or not job.get("committed")):
                raise JobError("Wait for this render to stop. Legacy jobs cannot be repaired safely.",409)
            if render and (job["status"] == "Cancelled" or not job.get("snapshot_id") and
                           (job.get("cache_removed") or not (self.directory(key)/"project.zip").is_file())):
                raise JobError("Use Submit Render for a cancelled job or an unavailable snapshot.",409)
            self.checking.add(key)
        try:
            missing = self.scan(key)
            with self.lock:
                if missing and render:
                    self.update(key, status="Queued", detail="Checking missing frames", error="", interruptions=0)
                    self.changed.set()
                elif not missing and job["status"] != "Cancelled":
                    self.update(key, status="Completed", detail="All frames verified", error="")
                elif missing and job["status"] == "Completed":
                    self.update(key, status="Failed", detail="Verification failed",
                                error="Missing or damaged images. Click Render missing frames.")
                return dict(self.get(key), missing_frames=missing)
        finally:
            with self.lock:
                self.checking.discard(key)
