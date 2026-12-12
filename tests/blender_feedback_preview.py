"""Render the real English sidebar in an isolated Blender GUI for visual QA."""
import sys
import time
from pathlib import Path
import addon_utils
import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "addon"))
addon_utils.enable("rendash", default_set=True)
import rendash

prefs = bpy.context.preferences.addons["rendash"].preferences
prefs.auto_refresh = False
rendash._state["busy"] = True
rendash._state["submission"] = {
    "stage": "UPLOADING", "title": "Uploading project", "fraction": 0.63,
    "bytes_done": 645 * 1024 ** 2, "bytes_total": 1024 ** 3, "rate": 12.8 * 1024 ** 2,
    "remaining": 29.6, "started": time.monotonic() - 52, "updated": time.monotonic(),
}


def activate():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.spaces.active.show_region_ui = True
                area.tag_redraw()
    bpy.app.timers.register(select_tab, first_interval=0.5)


def select_tab():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                for region in area.regions:
                    if region.type == "UI":
                        region.active_panel_category = "Rendash"
                area.tag_redraw()
    bpy.app.timers.register(capture, first_interval=1)


def capture():
    bpy.ops.wm.screenshot(filepath=str(root / "validation/submission-progress-ui.png"))
    print("RENDASH_FEEDBACK_UI_CAPTURED", flush=True)
    bpy.app.timers.register(quit_app, first_interval=0.3)


def quit_app():
    bpy.ops.wm.quit_blender()


bpy.app.timers.register(activate, first_interval=0.5)
