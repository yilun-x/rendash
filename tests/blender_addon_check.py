"""Executed by real Blender; keeps bpy work on its main thread."""
import sys
from pathlib import Path
import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "addon"))
import rendash

rendash.register()
assert hasattr(bpy.types.WindowManager, "rendash")
assert bpy.context.window_manager.rendash.kind == "STILL"
assert bpy.context.window_manager.rendash.device == "PROJECT"
assert bpy.ops.rendash.submit.poll()
rendash.unregister()
assert not hasattr(bpy.types.WindowManager, "rendash")
rendash.register()
rendash.unregister()
import importlib
importlib.reload(rendash)
rendash.register()
assert "feedback" in __import__("inspect").signature(rendash.Client.upload).parameters
rendash.unregister()
print("RENDASH_ADDON_CHECK_OK")
