"""Exercise the actual add-on buttons against a running local test node."""
import sys
import time
from pathlib import Path
import addon_utils
import bpy

root, port, token = sys.argv[sys.argv.index("--") + 1:]
root = Path(root)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
addon_utils.enable("rendash", default_set=True)
import rendash

bpy.ops.wm.open_mainfile(filepath=str(root / "original.blend"))
prefs = bpy.context.preferences.addons["rendash"].preferences
prefs.host, prefs.port, prefs.token = "127.0.0.1", int(port), token
prefs.auto_refresh = False
prefs.download_dir = str(root / "downloads")


def drain():
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        rendash.timer()
        if not rendash._state["busy"]:
            break
        time.sleep(0.05)
    assert not rendash._state["busy"], rendash._state["detail"]
    assert rendash._state["online"], rendash._state["detail"]


assert bpy.ops.rendash.test_connection() == {"FINISHED"}
drain()
destination = Path(root / "Client Work").resolve()
location = next(item for item in rendash._state["health"]["output_locations"] if item["path"] == str(destination))
assert bpy.ops.rendash.choose_output(location=location["id"]) == {"FINISHED"}
bpy.context.scene.rendash_output_subfolder = "Film A/Shot 010"
original = bpy.data.filepath
bpy.ops.wm.save_as_mainfile(filepath=original)
bpy.ops.wm.open_mainfile(filepath=original)
assert bpy.context.scene.rendash_output_location == location["id"]
assert bpy.context.scene.rendash_output_subfolder == "Film A/Shot 010"
bpy.context.window_manager.rendash.kind = "ANIMATION"
image = bpy.data.images.get("External texture")
assert not image.packed_file
assert bpy.ops.rendash.submit() == {"FINISHED"}
assert rendash._state["busy"]
assert rendash._state["submission"]["stage"] == "SAVING"
drain()
assert rendash._state["submission"]["accepted"] is True, rendash._state["detail"]
assert rendash._state["submission"]["stage"] == "SUBMITTED"
assert rendash._state["submission"]["fraction"] == 1
assert bpy.data.filepath == original
assert not image.packed_file
settings = bpy.context.window_manager.rendash
assert len(settings.jobs) == 1, rendash._state["detail"]
deadline = time.monotonic() + 180
while time.monotonic() < deadline:
    bpy.ops.rendash.refresh()
    drain()
    if settings.jobs[0].status in {"Completed", "Failed"}:
        break
    time.sleep(0.1)
assert settings.jobs[0].status == "Completed", settings.jobs[0].error
bpy.ops.rendash.job_action(action="files")
drain()
assert len(rendash._state["files"]) == 2
assert settings.jobs[0].saved_frames == settings.jobs[0].total_frames == 2
path = Path(settings.jobs[0].output_path)
assert path == destination / "Film A/Shot 010/Render 001"
assert sorted(f.name for f in path.glob("*.png")) == ["frame_000001.png", "frame_000002.png"]
assert not (root / "downloads").exists()
assert bpy.ops.rendash.job_action(action="copy_path") == {"FINISHED"}
bpy.ops.rendash.job_action(action="download")
drain()
images = list((root / "downloads").rglob("*.png"))
assert len(images) == 1
assert images[0].read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
bpy.ops.rendash.job_action(action="logs")
drain()
assert any(t.name.startswith("Rendash Log") for t in bpy.data.texts)
bpy.ops.rendash.job_action(action="archive")
drain()
assert len(list((root / "downloads").rglob("*.png"))) == 2
bpy.ops.rendash.job_action(action="verify-frames")
drain()
assert rendash._state["data"][settings.jobs[0].job_id]["verified_frames"] == 2
assert "2 / 2 verified" in rendash._state["detail"],rendash._state["detail"]
bpy.ops.rendash.job_action(action="repair")
drain()
assert settings.jobs[0].status=="Completed"
bpy.ops.rendash.cache()
drain()
assert len(rendash._state["cache"])==1
# A local packaging failure must stay visible even when jobs refresh normally.
(root / "texture.png").unlink()
bpy.ops.rendash.submit()
drain()
assert rendash._state["submission"]["stage"] == "FAILED", rendash._state["detail"]
assert "Missing resources" in rendash._state["submission"]["error"]
bpy.ops.rendash.refresh()
drain()
assert rendash._state["submission"]["stage"] == "FAILED"
assert len(settings.jobs) == 1  # Failure never created a second remote render.
addon_utils.disable("rendash", default_set=True)
print("RENDASH_OPERATOR_CHECK_OK")
