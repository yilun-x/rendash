bl_info = {
    "name": "Rendash", "author": "Rendash contributors", "version": (0, 3, 1),
    "blender": (4, 2, 0), "location": "3D Viewport > Sidebar > Rendash",
    "description": "Render remotely. Keep creating locally.", "category": "Render",
}

import json
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty, StringProperty

# Blender can reload an add-on's entrypoint while keeping its previous helper
# modules cached. Refresh them in dependency order when enabling an update.
import importlib
for _helper in ("feedback", "client", "submission"):
    _module = sys.modules.get(__package__ + "." + _helper)
    if _module is not None:
        importlib.reload(_module)

from .client import Client, ClientError, parse_pairing_code
from .discovery import LAN_PROOF, discover
from .feedback import duration_text, render_feedback, size_text
from .submission import SubmissionUnconfirmed, submit_snapshot, version_problem
from .scripts.scene_checks import scene_problem

_events = queue.Queue()
_stop = threading.Event()
_worker_context = threading.local()
_state = {"busy": False, "online": False, "status": "Not connected", "detail": "", "last_poll": 0,
          "files": [], "files_job": "", "endpoint": None, "health": {}, "next_connect": 0,
          "discovered": [], "searched": False,
          "submission": None, "pending_capture": None, "focus_job": "", "progress_owned": False}


def preferences(context=None):
    return (context or bpy.context).preferences.addons[__package__].preferences


def client():
    p = preferences()
    return Client(p.host, p.port, p.token)


def endpoint():
    p = preferences()
    return (p.host, p.port, p.token)


def emit(event):
    if getattr(_worker_context, "stop", _stop) is _stop and not _stop.is_set():
        _events.put(event)


def progress(value, detail):
    emit(("progress", detail + " · %d%%" % (100 * value)))


def end_submission_progress():
    if _state["progress_owned"]:
        bpy.context.window_manager.progress_end()
        for window in bpy.context.window_manager.windows:
            window.workspace.status_text_set(None)
        _state["progress_owned"] = False


def launch(work, quiet=False, connection_errors=False, reserved=False, submission=False):
    if _state["busy"] and not reserved:
        return False
    _state["busy"] = True
    if not quiet:
        _state["detail"] = "Working…"
    stop_event = _stop
    def run():
        _worker_context.stop = stop_event
        try:
            work(stop_event)
        except Exception as exc:
            if submission:
                emit(("submission_error", {"message": str(exc), "uncertain": isinstance(exc, SubmissionUnconfirmed)}))
            else:
                emit(("connection_error" if connection_errors else "error", str(exc)))
        finally:
            emit(("done", None))
    threading.Thread(target=run, name="Rendash network", daemon=True).start()
    return True


def selected_job(context):
    settings = context.window_manager.rendash
    return settings.jobs[settings.job_index] if settings.jobs and settings.job_index < len(settings.jobs) else None


class RENDASH_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    host: StringProperty(name="Node IP", description="Windows LAN or Tailscale IPv4 address", default="127.0.0.1")
    port: IntProperty(name="Port", default=9486, min=1, max=65535)
    token: StringProperty(name="Access Token", subtype="PASSWORD", description="Copy from the Windows node setup window")
    download_dir: StringProperty(name="Download Folder", subtype="DIR_PATH", default="~/Downloads/Rendash")
    auto_refresh: BoolProperty(name="Auto-refresh jobs", default=True)
    show_connection: BoolProperty(name="Connection settings", default=False)

    def draw(self, context):
        self.layout.label(text="Render remotely. Keep creating locally.")
        for prop in ("host", "port", "token", "download_dir", "auto_refresh"):
            self.layout.prop(self, prop)
        self.layout.label(text="Use a trusted LAN or Tailscale. HTTP tokens are saved in Blender preferences.", icon="INFO")
        self.layout.operator("rendash.test_connection")


class RENDASH_Job(bpy.types.PropertyGroup):
    job_id: StringProperty()
    name: StringProperty()
    status: StringProperty()
    detail: StringProperty()
    error: StringProperty()
    created_at: StringProperty()
    device_info: StringProperty()
    output_path: StringProperty()
    saved_frames: IntProperty(default=-1)
    total_frames: IntProperty()
    progress: IntProperty(min=0, max=100)
    render_factor: FloatProperty(default=-1)
    render_label: StringProperty()
    render_eta: StringProperty()


class RENDASH_Settings(bpy.types.PropertyGroup):
    jobs: CollectionProperty(type=RENDASH_Job)
    job_index: IntProperty(default=0, min=0)
    kind: EnumProperty(name="Render", items=[("STILL", "Still Image", "Render the current frame"),
                                              ("ANIMATION", "Animation", "Use the scene frame range and step")])
    device: EnumProperty(name="Device", items=[("PROJECT", "Project Settings", "Use the scene's Cycles CPU/GPU setting"),
                                                ("GPU", "GPU", "Require the node's GPU for Cycles; no CPU fallback"),
                                                ("CPU", "CPU (Cycles)", "Use CPU rendering")])
    result_index: IntProperty(default=0, min=0)


class RENDASH_OT_choose_output(bpy.types.Operator):
    bl_idname = "rendash.choose_output"
    bl_label = "Choose output folder"
    location: StringProperty()

    def execute(self, context):
        if not any(item["id"] == self.location for item in _state["health"].get("output_locations", [])):
            self.report({"ERROR"}, "Reconnect to refresh the available output folders.")
            return {"CANCELLED"}
        context.scene.rendash_output_location = self.location
        return {"FINISHED"}


class RENDASH_MT_outputs(bpy.types.Menu):
    bl_label = "Save on render PC"

    def draw(self, context):
        for item in _state["health"].get("output_locations", []):
            button = self.layout.operator("rendash.choose_output", text=item["label"] + " · " + item["path"])
            button.location = item["id"]


class RENDASH_UL_jobs(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row()
        row.label(text=item.name, icon="RENDER_STILL")
        label = item.status
        if item.status == "Rendering" and item.render_factor >= 0:
            label += " · " + ("Samples " if item.render_label.startswith("Current samples") else "Frames ") + "%d%%" % (100 * item.render_factor)
        row.label(text=label)


class RENDASH_OT_test(bpy.types.Operator):
    bl_idname = "rendash.test_connection"
    bl_label = "Test Connection"
    bl_description = "Authenticate with the render node and save connection settings"

    def execute(self, context):
        try:
            connect(endpoint(), remember=True)
        except Exception as exc:
            _state["detail"] = str(exc)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


def check_connection(address, remember):
    c = Client(*address)
    health = c.request("GET", "health")
    if health.get("name") != "Rendash" or health.get("api_version") != 1:
        raise ClientError("Update the Windows Rendash node to the same Rendash release as this add-on.")
    if address[2] == LAN_PROOF and not health.get("lan_access"):
        raise ClientError("Automatic access is off on this node. Enable Trust this LAN in Windows Setup or use a pairing code.")
    jobs = c.request("GET", "jobs")["jobs"]
    emit(("connected", (health, address, remember)))
    emit(("jobs", jobs))


def connect(address, remember=False, quiet=False):
    return launch(lambda stop: check_connection(address, remember), quiet=quiet, connection_errors=True)


def scan_lan():
    def work(stop):
        try:
            nodes = discover(stop.is_set)
        except OSError as exc:
            raise ClientError("Local discovery could not run. Check this computer's LAN connection and Local Network permission, or use a pairing code.") from exc
        emit(("discovered", nodes))
        if len(nodes) == 1:
            _, host, port = nodes[0]
            check_connection((host, port, LAN_PROOF), True)
    _state.update(searched=True, detail="Looking for Rendash nodes on this local network…")
    return launch(work, quiet=True, connection_errors=True)


class RENDASH_OT_discover(bpy.types.Operator):
    bl_idname = "rendash.discover"
    bl_label = "Find render nodes"

    def execute(self, context):
        if not _state["busy"]:
            scan_lan()
        return {"FINISHED"}


class RENDASH_OT_connect_lan(bpy.types.Operator):
    bl_idname = "rendash.connect_lan"
    bl_label = "Connect to LAN node"
    host: StringProperty()
    port: IntProperty()

    def execute(self, context):
        if any(host == self.host and port == self.port for _, host, port in _state["discovered"]):
            connect((self.host, self.port, LAN_PROOF), remember=True)
        return {"FINISHED"}


class RENDASH_OT_pair(bpy.types.Operator):
    bl_idname = "rendash.pair"
    bl_label = "Pair from Clipboard"
    bl_description = "Use the pairing code copied from Rendash Setup on Windows"

    def execute(self, context):
        try:
            connect(parse_pairing_code(context.window_manager.clipboard), remember=True)
        except ClientError as exc:
            _state["detail"] = str(exc)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class RENDASH_OT_refresh(bpy.types.Operator):
    bl_idname = "rendash.refresh"
    bl_label = "Refresh Jobs"

    def execute(self, context):
        try:
            address = endpoint()
            submission = _state["submission"]
            pending = submission.get("job_id") if submission and submission["stage"] == "UNKNOWN" else None
            if pending and endpoint() == _state["endpoint"]:
                def work(stop):
                    c = Client(*address)
                    job = c.request("GET", "jobs/" + pending)
                    if job["uploaded"] and not job["committed"] and job["status"] == "Preparing":
                        c.request("POST", "jobs/" + pending + "/commit", {})
                    check_connection(address, False)
                launch(work, connection_errors=True)
            else:
                connect(address)
        except Exception as exc:
            _state["detail"] = str(exc)
            self.report({"ERROR"}, str(exc))
        return {"FINISHED"}


class RENDASH_OT_submit(bpy.types.Operator):
    bl_idname = "rendash.submit"
    bl_label = "Submit Render"
    bl_description = "Save a snapshot, pack supported resources and upload it for remote rendering"

    def execute(self, context):
        if _state["busy"]:
            return {"CANCELLED"}
        if _state["submission"] and _state["submission"]["stage"] == "UNKNOWN":
            self.report({"ERROR"}, "Refresh Jobs to confirm the previous submission first.")
            return {"CANCELLED"}
        if not bpy.data.filepath:
            error = "Save your project once before submitting so resource paths can be resolved."
            _state["submission"] = {"stage": "FAILED", "title": "Submission failed", "error": error,
                                    "started": time.monotonic(), "updated": time.monotonic()}
            self.report({"ERROR"}, error)
            return {"CANCELLED"}
        try:
            temporary = tempfile.TemporaryDirectory(prefix="rendash-")
        except OSError as exc:
            _state["detail"] = "Could not create a temporary folder. Check free disk space and try again. " + str(exc)
            return {"CANCELLED"}
        try:
            c = client()
            scene = context.scene
            settings = context.window_manager.rendash
            original_path = bpy.data.filepath
            options = {"name": Path(original_path).stem, "kind": settings.kind, "device": settings.device,
                       "blender_version": bpy.app.version_string,
                       "frame": scene.frame_current, "frame_start": scene.frame_start,
                       "frame_end": scene.frame_end, "frame_step": scene.frame_step}
            options["output_location"] = scene.rendash_output_location
            options["output_subfolder"] = scene.rendash_output_subfolder
            problem = scene_problem(scene, settings.device)
            if problem:
                raise ClientError(problem)
            snapshot = Path(temporary.name).resolve() / "snapshot.blend"
            blender = bpy.app.binary_path
            stop = _stop
            _state["busy"] = True
            _state["detail"] = ""
            _state["submission"] = {"stage": "SAVING", "title": "Saving project snapshot",
                                    "fraction": None, "started": time.monotonic(),
                                    "updated": time.monotonic(), "accepted": False}
            context.window_manager.progress_begin(0, 100)
            _state["progress_owned"] = True

            def capture():
                if stop.is_set():
                    temporary.cleanup()
                    return
                try:
                    if bpy.data.filepath != original_path:
                        raise ClientError("The open project changed. Submit the new project again.")
                    # The first draw happens before this main-thread save. Large
                    # Blender snapshots can pause the UI; no fabricated ETA is shown.
                    result = bpy.ops.wm.save_as_mainfile(filepath=str(snapshot), check_existing=False,
                                                        copy=True, relative_remap=True, compress=False)
                    if "FINISHED" not in result or not snapshot.is_file():
                        raise ClientError("Could not save a temporary project copy. Check free space on this computer, then retry.")
                    def work(stopped):
                        try:
                            job = submit_snapshot(c, blender, snapshot, options,
                                                  lambda data: emit(("submission_progress", data)), stopped.is_set)
                            emit(("submitted", job))
                            try:
                                emit(("jobs", c.request("GET", "jobs")["jobs"]))
                            except Exception:
                                emit(("notice", "Render accepted. Job refresh is temporarily unavailable; click Refresh Jobs."))
                        finally:
                            temporary.cleanup()
                    launch(work, quiet=True, reserved=True, submission=True)
                except Exception as exc:
                    temporary.cleanup()
                    emit(("submission_error", {"message": str(exc), "uncertain": False}))
                    emit(("done", None))
            _state["pending_capture"] = (time.monotonic() + 0.25, capture)
            self.report({"INFO"}, "Submission started. Follow the Submission panel for preparation and upload progress.")
        except Exception as exc:
            temporary.cleanup()
            _state["busy"] = False
            _state["submission"] = {"stage": "FAILED", "title": "Submission failed", "error": str(exc),
                                    "started": time.monotonic(), "updated": time.monotonic()}
            end_submission_progress()
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class RENDASH_OT_action(bpy.types.Operator):
    bl_idname = "rendash.job_action"
    bl_label = "Job Action"
    action: StringProperty()

    def execute(self, context):
        job = selected_job(context)
        if not job:
            return {"CANCELLED"}
        job_id, action = job.job_id, self.action
        if action == "copy_path":
            context.window_manager.clipboard = job.output_path
            self.report({"INFO"}, "Render PC path copied.")
            return {"FINISHED"}
        try:
            c = client()
            c.validate_job_id(job_id)
            output = Path(bpy.path.abspath(preferences().download_dir)).expanduser().resolve() / job_id
            files = list(_state["files"]) if _state["files_job"] == job_id else []
            index = context.window_manager.rendash.result_index
            name = files[min(index, len(files) - 1)]["name"] if files else None
            def work(stop):
                if action == "cancel":
                    c.request("POST", "jobs/" + job_id + "/cancel", {})
                    emit(("jobs", c.request("GET", "jobs")["jobs"]))
                elif action == "logs":
                    emit(("logs", (job_id, c.request("GET", "jobs/" + job_id + "/logs")["text"])))
                elif action == "files":
                    emit(("files", (job_id, c.request("GET", "jobs/" + job_id + "/files")["files"])))
                elif action in {"download", "preview"}:
                    if not name:
                        raise ClientError("Click View Results and select an output file first.")
                    path = c.download(job_id, name, output / name, progress, stop.is_set)
                    emit(("preview" if action == "preview" else "downloaded", path))
                elif action == "archive":
                    path = c.download(job_id, None, output / "results.zip", progress, stop.is_set)
                    emit(("downloaded", path))
            launch(work)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
        return {"FINISHED"}


def wrapped(layout, text, width=None):
    import textwrap
    if width is None:
        region = bpy.context.region
        width = max(22, min(65, int((region.width - 40) / 7))) if region else 45
    for line in textwrap.wrap(text, width=width)[:12]:
        layout.label(text=line)


def draw_submission(layout):
    data = _state["submission"]
    if not data:
        return
    if data["stage"] == "SUBMITTED":
        layout.label(text="Accepted · You can close Blender", icon="CHECKMARK")
        return
    box = layout.box()
    stage = data["stage"]
    failed = stage in {"FAILED", "UNKNOWN"}
    box.alert = failed
    step = {"SAVING": 1, "CONNECTING": 1, "PACKING": 2, "CREATING": 3,
            "CHECKSUM": 3, "UPLOADING": 3, "VERIFYING": 4, "COMMITTING": 4}.get(stage)
    box.label(text="Submission" + (" · Step %d/4" % step if step else ""),
              icon="ERROR" if failed else "CHECKMARK" if stage == "SUBMITTED" else "TIME")
    wrapped(box, data["title"])
    if data.get("resource_count"):
        wrapped(box, "External textures: %d files · %s" % (data["resource_count"], size_text(data["resource_bytes"])))
    fraction = data.get("fraction")
    if fraction is not None:
        box.progress(factor=max(0, min(1, fraction)), type="BAR", text="%d%%" % (100 * fraction))
    if stage in {"PACKING", "CHECKSUM", "UPLOADING"} and data.get("bytes_total"):
        box.label(text=size_text(data.get("bytes_done", 0)) + " / " + size_text(data["bytes_total"]))
    if stage == "UPLOADING":
        box.label(text="Speed: " + (size_text(data["rate"]) + "/s" if data.get("rate") else "Measuring…"))
        box.label(text="Estimated upload remaining: " + (duration_text(data["remaining"]) if data.get("remaining") is not None else "Measuring…"))
        idle = time.monotonic() - data["updated"]
        if idle > 5:
            wrapped(box, "No new upload data for %s. Waiting for the connection…" % duration_text(idle))
    elif stage in {"SAVING", "CONNECTING", "PACKING", "CREATING", "CHECKSUM"}:
        box.label(text="Keep Blender open until accepted.")
        if stage == "SAVING":
            wrapped(box, "Blender may pause while saving a large snapshot.")
        elif stage == "PACKING":
            wrapped(box, "Preparation time depends on the scene and resources. Upload starts after this step.")
    elif stage in {"VERIFYING", "COMMITTING"}:
        wrapped(box, "Keep Blender open until the node confirms acceptance.")
    elif stage == "SUBMITTED":
        box.label(text="Node status: " + data.get("remote_status", "Queued"))
        wrapped(box, data.get("remote_error") or "Upload verified and render accepted. You can disconnect now.")
    elif failed:
        wrapped(box, data["error"])
        if stage == "UNKNOWN":
            box.operator("rendash.refresh", text="Check Submission", icon="FILE_REFRESH")
        elif "Missing resources:" in data["error"]:
            box.operator("file.find_missing_files", text="Find Missing Files", icon="FILE_FOLDER")
            wrapped(box, "Choose the folder containing your source files, then submit again.")
        elif "folder" in data["error"].lower() and _state["health"].get("output_locations"):
            box.menu("RENDASH_MT_outputs", text="Choose another folder", icon="FILE_FOLDER")
            wrapped(box, "Check the project subfolder below, then click Submit Render again.")
        else:
            wrapped(box, "After making the change, click Submit Render again.")
        box.operator("rendash.copy_submission_error", text="Copy Error", icon="COPYDOWN")
    if stage == "UPLOADING":
        box.label(text="Keep Blender open until accepted.")
    if stage not in {"SUBMITTED", "FAILED", "UNKNOWN"}:
        box.label(text="Elapsed: " + duration_text(time.monotonic() - data["started"]))
        if fraction is None:
            box.label(text="Time remaining: unavailable for this step.")
    if data.get("job_id"):
        box.label(text="Job: " + data["job_id"][:12])


class RENDASH_OT_copy_error(bpy.types.Operator):
    bl_idname = "rendash.copy_submission_error"
    bl_label = "Copy Submission Error"

    def execute(self, context):
        data = _state["submission"] or {}
        context.window_manager.clipboard = data.get("error", "")
        self.report({"INFO"}, "Submission error copied.")
        return {"FINISHED"}


class RENDASH_PT_panel(bpy.types.Panel):
    bl_label = "Rendash"
    bl_idname = "RENDASH_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rendash"

    def draw(self, context):
        layout = self.layout
        p = preferences(context)
        settings = context.window_manager.rendash
        connection = layout.column()
        connection.enabled = not _state["busy"]
        connected = _state["online"] and endpoint() == _state["endpoint"]
        layout.label(text=_state["status"] if connected else "Connect a render node",
                     icon="CHECKMARK" if connected else "UNLINKED")
        if not connected:
            for label, host, port in _state["discovered"]:
                choice = connection.operator("rendash.connect_lan", text=f"{label} · {host}", icon="LINKED")
                choice.host, choice.port = host, port
            connection.operator("rendash.discover", icon="VIEWZOOM")
            wrapped(connection, "For Tailscale or a protected node, copy a pairing code from Windows Setup.")
            connection.operator("rendash.pair", icon="PASTEDOWN")
            if p.token:
                connection.operator("rendash.test_connection", text="Reconnect", icon="LINKED")
        connection.prop(p, "show_connection", toggle=True)
        if p.show_connection:
            connection.prop(p, "host")
            connection.prop(p, "port")
            if p.token != LAN_PROOF:
                connection.prop(p, "token")
            connection.operator("rendash.test_connection", icon="LINKED")
            connection.prop(p, "download_dir")
            connection.prop(p, "auto_refresh")
        if _state["detail"]:
            wrapped(layout.box(), _state["detail"])
        draw_submission(layout)
        if not connected:
            return
        problem = version_problem(bpy.app.version_string, _state["health"].get("blender_version"))
        if problem:
            box = layout.box()
            box.alert = True
            wrapped(box, problem)
        submit = layout.box()
        submit.enabled = not _state["busy"] and not problem
        submit.prop(settings, "kind")
        submit.prop(settings, "device")
        scene = context.scene
        submit.label(text=("Current frame: %s" % scene.frame_current if settings.kind == "STILL" else
                           "Frames: %s–%s · Step %s" % (scene.frame_start, scene.frame_end, scene.frame_step)))
        locations = _state["health"].get("output_locations")
        if locations:
            selected = next((item for item in locations if item["id"] == scene.rendash_output_location), None)
            submit.label(text="Save on render PC")
            submit.menu("RENDASH_MT_outputs", text=selected["label"] if selected else "Choose another folder", icon="FILE_FOLDER")
            if selected:
                wrapped(submit, selected["path"])
            else:
                wrapped(submit, "This project's saved location is unavailable on this node.")
            submit.prop(scene, "rendash_output_subfolder")
        else:
            wrapped(submit, "Update the Windows node to choose a render folder. The current node uses its task folder.")
        if not bpy.data.filepath:
            wrapped(submit, "Save this project before submitting a render.")
            submit.operator("wm.save_as_mainfile", text="Save Project", icon="FILE_TICK")
        elif not _state["submission"] or _state["submission"]["stage"] != "UNKNOWN":
            submit.operator("rendash.submit", icon="RENDER_STILL")
        row = layout.row()
        row.label(text="Render Jobs")
        row.enabled = not _state["busy"]
        row.operator("rendash.refresh", text="", icon="FILE_REFRESH")
        layout.template_list("RENDASH_UL_jobs", "", settings, "jobs", settings, "job_index", rows=4)
        job = selected_job(context)
        if job:
            detail = layout.box()
            detail.label(text=job.status + " · " + job.created_at[:19].replace("T", " ") + " UTC")
            if job.status not in {"Rendering", "Completed"}:
                wrapped(detail, job.detail)
            if job.status == "Rendering":
                if job.render_factor >= 0:
                    detail.progress(factor=job.render_factor, type="BAR", text=job.render_label)
                else:
                    wrapped(detail, job.render_label)
                if job.render_eta:
                    wrapped(detail, job.render_eta)
            if job.total_frames and job.saved_frames >= 0:
                if job.total_frames == 1 and job.saved_frames == 1:
                    label = "Image saved on render PC"
                elif job.total_frames == 1:
                    label = "Image not saved yet"
                else:
                    label = f"{job.saved_frames} / {job.total_frames} frames saved on render PC"
                detail.label(text=label, icon="CHECKMARK" if job.saved_frames == job.total_frames else "FILE_IMAGE")
            if job.device_info:
                wrapped(detail, "Device: " + job.device_info)
            if job.output_path:
                wrapped(detail, job.output_path)
                detail.operator("rendash.job_action", text="Copy Windows Path", icon="COPYDOWN").action = "copy_path"
            if job.error:
                wrapped(detail, "Error: " + job.error)
                if job.status == "Failed":
                    wrapped(detail, "Open View Log for details. After fixing the issue, submit the project again.")
            actions = detail.column()
            actions.enabled = not _state["busy"] and endpoint() == _state["endpoint"]
            row = actions.row(align=True)
            row.operator("rendash.job_action", text="View Log", icon="TEXT").action = "logs"
            if job.status not in {"Completed", "Failed", "Cancelled"}:
                row.operator("rendash.job_action", text="Cancel", icon="CANCEL").action = "cancel"
            else:
                row.operator("rendash.job_action", text="View Results", icon="IMAGE_DATA").action = "files"
                if _state["files_job"] == job.job_id:
                    files = _state["files"]
                    if files:
                        actions.prop(settings, "result_index", text="File Index")
                        item = files[min(settings.result_index, len(files) - 1)]
                        wrapped(actions, item["name"] + " · %.1f MB" % (item["size"] / 1024 ** 2))
                        row = actions.row(align=True)
                        row.operator("rendash.job_action", text="Download").action = "download"
                        row.operator("rendash.job_action", text="Preview").action = "preview"
                        actions.operator("rendash.job_action", text="Download All (.zip)").action = "archive"
                    else:
                        actions.label(text="No output files.")


def timer():
    if _stop.is_set():
        return None
    pending = _state["pending_capture"]
    if pending and time.monotonic() >= pending[0]:
        _state["pending_capture"] = None
        pending[1]()
    try:
        while True:
            kind, value = _events.get_nowait()
            if kind == "done":
                _state["busy"] = False
                end_submission_progress()
            elif kind == "submission_progress":
                data = _state["submission"]
                if data:
                    if data.get("title") != value.get("title") or data["stage"] != value["stage"]:
                        for field in ("bytes_done", "bytes_total", "rate", "remaining", "fraction"):
                            data.pop(field, None)
                    data.update(value, updated=time.monotonic())
                    if value.get("fraction") is not None:
                        bpy.context.window_manager.progress_update(100 * value["fraction"])
            elif kind == "submission_error":
                data = _state["submission"] or {"started": time.monotonic()}
                data.update(stage="UNKNOWN" if value["uncertain"] else "FAILED",
                            title="Submission not confirmed" if value["uncertain"] else "Submission failed",
                            error=value["message"], fraction=None, accepted=None if value["uncertain"] else False)
                _state["submission"] = data
                print("Rendash submission:", value["message"])
            elif kind == "submitted":
                _state["submission"].update(stage="SUBMITTED", title="Upload confirmed · Render accepted", fraction=1.0,
                                            job_id=value["id"], remote_status=value["status"], accepted=True)
                _state["focus_job"] = value["id"]
                _state["detail"] = ""
            elif kind == "notice":
                _state["detail"] = value
            elif kind == "discovered":
                _state["discovered"] = value
                _state["detail"] = ("Choose a render node." if value else
                                    "No nodes found. In Windows Setup, check that the node is running with Trust this LAN enabled. Try again or use a pairing code.")
            elif kind in {"error", "connection_error"}:
                _state["detail"] = value
                if kind == "connection_error":
                    _state["online"] = False
                    _state["status"] = "Offline"
                    _state["next_connect"] = time.monotonic() + 15
            elif kind == "progress":
                _state["detail"] = value
            elif kind == "node_status":
                _state["online"] = True
                _state["status"] = value
            elif kind == "connected":
                health, e, remember = value
                if _state["endpoint"] != e:
                    _state.update(files=[], files_job="")
                was_online = _state["online"]
                _state.update(online=True, status=health["status"] + " · Blender " + health.get("blender_version", "unknown"),
                              endpoint=e, health=health)
                if remember:
                    p = preferences()
                    p.host, p.port, p.token = e
                    saved = bpy.ops.wm.save_userpref()
                    _state["detail"] = ("" if "FINISHED" in saved else
                                        "Connected for this session. Save Preferences to remember this node.")
                elif not was_online:
                    _state["detail"] = ""
            elif kind == "jobs":
                settings = bpy.context.window_manager.rendash
                current = selected_job(bpy.context)
                old_id = _state["focus_job"] or (current.job_id if current else "")
                settings.jobs.clear()
                for index, data in enumerate(value):
                    item = settings.jobs.add()
                    for key in ("name", "status", "detail", "error", "created_at", "output_path"):
                        setattr(item, key, data.get(key, ""))
                    item.saved_frames = data.get("saved_frames", -1)
                    item.total_frames = data.get("total_frames", 0)
                    item.job_id = data["id"]
                    item.progress = max(0, min(100, int(data["progress"] * 100)))
                    factor, item.render_label, item.render_eta = render_feedback(data)
                    item.render_factor = -1 if factor is None else factor
                    item.device_info = "; ".join(d["name"] + " (" + d["type"] + ")" for d in data.get("devices", []))
                    if item.job_id == old_id:
                        settings.job_index = index
                        _state["focus_job"] = ""
                    submission = _state["submission"]
                    if submission and submission.get("job_id") == item.job_id and submission.get("accepted"):
                        submission.update(remote_status=data["status"], remote_error=data.get("error", ""))
                    elif submission and submission["stage"] == "UNKNOWN" and submission.get("job_id") == item.job_id:
                        if data.get("committed"):
                            submission.update(stage="SUBMITTED", title="Render accepted", accepted=True,
                                              remote_status=data["status"], remote_error=data.get("error", ""), fraction=1.0)
                        elif data["status"] in {"Failed", "Cancelled"}:
                            submission.update(stage="FAILED", title="Render was not accepted", accepted=False,
                                              error="The previous upload was never queued. You can submit it again.")
                settings.job_index = min(settings.job_index, max(0, len(settings.jobs) - 1))
            elif kind == "files":
                _state["files_job"], _state["files"] = value
                bpy.context.window_manager.rendash.result_index = 0
                _state["detail"] = "%d output file(s) available." % len(value[1])
            elif kind == "logs":
                job_id, text = value
                block = bpy.data.texts.get("Rendash Log " + job_id[:8]) or bpy.data.texts.new("Rendash Log " + job_id[:8])
                block.clear()
                block.write(text)
                if bpy.context.screen:
                    for area in bpy.context.screen.areas:
                        if area.type == "TEXT_EDITOR":
                            area.spaces.active.text = block
                _state["detail"] = "Log loaded. Open Blender's Text Editor and select: " + block.name
            elif kind == "downloaded":
                _state["detail"] = "Saved: " + value
            elif kind == "preview":
                image = bpy.data.images.load(value, check_existing=True)
                if bpy.context.screen:
                    area = next((a for a in bpy.context.screen.areas if a.type == "IMAGE_EDITOR"), None)
                    if area:
                        area.spaces.active.image = image
                    else:
                        bpy.ops.render.view_show("INVOKE_DEFAULT")
                        for window in bpy.context.window_manager.windows:
                            for a in window.screen.areas:
                                if a.type == "IMAGE_EDITOR":
                                    a.spaces.active.image = image
                _state["detail"] = "Preview downloaded: " + value
    except queue.Empty:
        pass
    except Exception as exc:
        _state["detail"] = str(exc)
        _state["busy"] = False
    try:
        if (not _state["busy"] and not _state["searched"] and not preferences().token
                and bpy.context.screen and not bpy.app.background
                and any(area.type == "VIEW_3D" and area.spaces.active.show_region_ui
                        and any(region.type == "UI" and getattr(region, "active_panel_category", "") == "Rendash"
                                for region in area.regions) for area in bpy.context.screen.areas)):
            scan_lan()
        elif (not _state["busy"] and preferences().auto_refresh and preferences().token
                and (not _state["endpoint"] or endpoint() == _state["endpoint"])
                and time.monotonic() >= _state["next_connect"] and time.monotonic() - _state["last_poll"] > 4):
            _state["last_poll"] = time.monotonic()
            connect(endpoint(), quiet=True)
        for window in bpy.context.window_manager.windows:
            if _state["busy"] and _state["submission"] and _state["submission"]["stage"] not in {"SUBMITTED", "FAILED", "UNKNOWN"}:
                window.workspace.status_text_set("Rendash: " + _state["submission"]["title"])
            for area in window.screen.areas:
                if area.type in {"VIEW_3D", "STATUSBAR"}:
                    area.tag_redraw()
    except (KeyError, AttributeError):
        pass
    except ClientError as exc:
        _state.update(detail=str(exc), next_connect=time.monotonic() + 15)
    return 0.2


classes = (RENDASH_Preferences, RENDASH_Job, RENDASH_Settings, RENDASH_UL_jobs,
           RENDASH_OT_test, RENDASH_OT_pair, RENDASH_OT_discover, RENDASH_OT_connect_lan,
           RENDASH_OT_refresh, RENDASH_OT_submit, RENDASH_OT_action,
           RENDASH_OT_choose_output, RENDASH_MT_outputs, RENDASH_OT_copy_error, RENDASH_PT_panel)


def register():
    global _stop
    _stop = threading.Event()
    _state.update(busy=False, online=False, status="Not connected", detail="", last_poll=0,
                  files=[], files_job="", endpoint=None, health={}, next_connect=0, discovered=[], searched=False, submission=None,
                  pending_capture=None, focus_job="", progress_owned=False)
    while not _events.empty():
        _events.get_nowait()
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.rendash_output_location = StringProperty(name="Output location", default="default")
    bpy.types.Scene.rendash_output_subfolder = StringProperty(name="Project subfolder",
        description="Optional folder inside the selected location, for example Film A/Shot 010. Save your project to remember it")
    bpy.types.WindowManager.rendash = bpy.props.PointerProperty(type=RENDASH_Settings)
    bpy.app.timers.register(timer, first_interval=0.2, persistent=True)


def unregister():
    _stop.set()
    if bpy.app.timers.is_registered(timer):
        bpy.app.timers.unregister(timer)
    if _state["pending_capture"]:
        _state["pending_capture"][1]()  # stop flag makes deferred capture release its temporary folder.
        _state["pending_capture"] = None
    end_submission_progress()
    del bpy.types.Scene.rendash_output_location
    del bpy.types.Scene.rendash_output_subfolder
    del bpy.types.WindowManager.rendash
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
