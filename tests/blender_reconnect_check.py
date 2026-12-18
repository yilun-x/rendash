"""Run in two separate Blender processes, before and after autonomous rendering."""
import sys
import time
from pathlib import Path

import addon_utils
import bpy

root, port, token, phase = sys.argv[sys.argv.index("--") + 1:]
root = Path(root)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
addon_utils.enable("rendash", default_set=True)
import rendash

bpy.ops.wm.open_mainfile(filepath=str(root / "original.blend"))
prefs = bpy.context.preferences.addons["rendash"].preferences
prefs.host, prefs.port, prefs.token = "127.0.0.1", int(port), token
prefs.auto_refresh = False


def wait_for_node():
    deadline = time.monotonic() + 180
    while rendash._state["busy"] and time.monotonic() < deadline:
        rendash.timer()
        time.sleep(0.05)
    assert rendash._state["online"] and not rendash._state["busy"], rendash._state["detail"]


assert bpy.ops.rendash.refresh() == {"FINISHED"}
wait_for_node()
if phase == "submit":
    bpy.context.window_manager.rendash.kind = "ANIMATION"
    assert bpy.ops.rendash.submit() == {"FINISHED"}
    wait_for_node()
    submission = rendash._state["submission"]
    assert submission["accepted"], submission
    (root / "accepted-id").write_text(submission["job_id"])
else:
    job = rendash.selected_job(bpy.context)
    assert job.job_id == (root / "accepted-id").read_text()
    assert job.status == "Completed" and job.saved_frames == job.total_frames == 2
    assert len(list(Path(job.output_path).glob("*.png"))) == 2
print("RENDASH_RECONNECT_OK")
