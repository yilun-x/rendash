import json
import bpy

devices = []
if "cycles" in bpy.context.preferences.addons:
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for backend in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"):
        try:
            prefs.compute_device_type = backend
            prefs.get_devices()
            devices.extend({"name": d.name, "type": d.type, "backend": backend}
                           for d in prefs.devices if d.type == backend)
        except (TypeError, RuntimeError):
            continue
print("RENDASH_PROBE " + json.dumps({"blender_version": bpy.app.version_string, "devices": devices}), flush=True)
