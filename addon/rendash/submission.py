"""Background submission workflow. This module never calls Blender's UI API."""
import json
from pathlib import Path
import re
import subprocess
import time
import zipfile

from .client import ClientError, TransportError
from .transfers import Transfer


class SubmissionUnconfirmed(ClientError):
    pass


def version_problem(local, remote):
    def release(version):
        match = re.match(r"(\d+)\.(\d+)", str(version))
        return tuple(map(int, match.groups())) if match else None

    sender, node = release(local), release(remote)
    if sender and node and sender > node:
        return (f"This Mac uses Blender {local}, but the render node uses {remote}. "
                f"In Windows Rendash Setup, stop the node and select Blender {sender[0]}.{sender[1]} or newer "
                "under Advanced settings. Use detected Blender or Browse. Start the node and reconnect.")
    return ""


def submit_snapshot(client, blender, snapshot, options, notify, stopped, root=None, progress=None):
    snapshot = Path(snapshot)
    folder = snapshot.parent
    archive = folder / "project.zip"
    notify({"stage": "CONNECTING", "title": "Checking render node", "fraction": None})
    health = client.request("GET", "health")
    if health.get("api_version") != 1:
        raise ClientError("Update the Windows Rendash node to the same Rendash release as this add-on.")
    problem = version_problem(options.get("blender_version"), health.get("blender_version"))
    if problem:
        raise ClientError(problem)
    options = dict(options)
    if health.get("output_locations"):
        options.setdefault("output_location", "default")
        notify({"stage": "CONNECTING", "title": "Checking output folder on render PC", "fraction": None})
        client.request("POST", "outputs/check", {key: options[key] for key in ("output_location", "output_subfolder") if key in options})
    elif options.pop("output_location", "default") != "default" or options.pop("output_subfolder", ""):
        raise ClientError("Update the Windows Rendash node to 0.3.0 or newer to use this project's output folder.")
    prepare_project(blender, snapshot, archive, notify, stopped, options)
    with zipfile.ZipFile(archive) as package:
        schema = json.loads(package.read("manifest.json"))["schema"]
    if schema not in health.get("package_schemas", [1]):
        raise ClientError("This project contains external textures. Update the Windows Rendash node to 0.1.2 or newer and retry.")
    if stopped():
        raise ClientError("Submission stopped before uploading.")
    if archive.stat().st_size > health["max_upload_bytes"]:
        raise ClientError("This project exceeds the node's upload limit. Reduce the project or texture size, or ask the node owner to raise the limit.")
    notify({"stage": "CREATING", "title": "Creating remote task", "fraction": None})
    if root and "request_id" in health.get("capabilities",[]) and health.get("node_id"):
        notify({"stage":"CHECKSUM","title":"Saving verified project for recovery","fraction":None})
        task=Transfer.new(root,client,health,"upload",archive=archive,options=options)
        return task.run(client, progress or (lambda _: None), stopped)
    try:
        job_id = client.request("POST", "jobs", options)["id"]
    except TransportError as exc:
        raise SubmissionUnconfirmed("Legacy node lost the creation reply. Refresh Jobs and check for a matching task before resubmitting.") from exc
    notify({"stage": "CREATING", "title": "Remote task created; project not submitted yet",
            "job_id": job_id, "fraction": None})
    committing = False
    try:
        client.upload(job_id, archive, stopped=stopped, feedback=notify, chunk_size=health.get("upload_chunk_bytes", 0))
        notify({"stage": "COMMITTING", "title": "Upload verified; confirming render submission", "fraction": None})
        committing = True
        return client.request("POST", "jobs/" + job_id + "/commit", {})
    except Exception as original:
        try:
            job = client.request("GET", "jobs/" + job_id)
        except Exception:
            if committing:
                raise SubmissionUnconfirmed("Upload sent, but submission could not be confirmed. Refresh Jobs before submitting again. Job: " + job_id) from original
            raise original
        if job.get("uploaded") and not job["committed"] and not stopped():
            try:
                return client.request("POST", "jobs/" + job_id + "/commit", {})
            except ClientError as exc:
                raise SubmissionUnconfirmed("The node verified the upload. Click Check Submission to confirm the render.") from exc
        if job["committed"]:
            return job  # A lost commit response is a confirmed success on readback.
        raise original


def prepare_project(blender, snapshot, archive, notify, stopped, options=None):
    log_path = snapshot.parent / "prepare.log"
    notify({"stage": "PACKING", "title": "Starting background resource preparation", "fraction": None})
    script = Path(__file__).parent / "scripts/prepare.py"
    with log_path.open("wb") as log:
        process = subprocess.Popen([blender, "--background", "--factory-startup", "--disable-autoexec",
                                    "--python-exit-code", "20", "--python", str(script),
                                    "--", str(snapshot), str(archive), json.dumps(options or {})], stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        started = time.monotonic()
        offset, pending = 0, b""
        try:
            while True:
                with log_path.open("rb") as reader:
                    reader.seek(offset)
                    block = reader.read(1024 * 1024)
                    offset += len(block)
                lines = (pending + block).split(b"\n")
                pending = lines.pop()[-65536:]
                for line in lines:
                    prefix = b"RENDASH_PREPARE_PROGRESS "
                    if line.startswith(prefix):
                        notify(json.loads(line[len(prefix):]))
                if process.poll() is not None and not block:
                    break
                if stopped() or time.monotonic() - started > 1800:
                    raise ClientError("Project preparation stopped or timed out.")
                time.sleep(0.15)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    if process.returncode:
        with log_path.open("rb") as log:
            log.seek(max(0, log_path.stat().st_size - 256 * 1024))
            message = log.read().decode("utf-8", "replace")
        errors = [line.partition("RENDASH_PREPARE_ERROR ")[2] for line in message.splitlines()
                  if "RENDASH_PREPARE_ERROR " in line]
        raise ClientError(errors[-1] if errors else
                          "Blender could not prepare the project. Check free space on this computer and confirm the project opens here. " + message[-1200:])
    if not archive.is_file():
        raise ClientError("Blender exited before creating the upload package. Reopen the project in the same Blender version and try again.")
