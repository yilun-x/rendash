"""Executed only by the node's Blender subprocess, never supplied by a client."""
import json
import uuid
import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from integrity import exclusive, frames, publish, save
from media import collect_media
from resources import external_paths
from scene_checks import compositor_writes_files, scene_problem


def event(**value):
    print("RENDASH_EVENT " + json.dumps(value), flush=True)


def main():
    job_dir = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
    project = Path(sys.argv[sys.argv.index("--") + 3])
    options = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    if options["status"] != "Rendering" or options.get("cancel_requested"):
        raise RuntimeError("Render stopped before startup.")
    # Open after factory startup and with scripts disabled. Never trust a project's handlers.
    try:
        bpy.ops.wm.open_mainfile(filepath=str(project / "project.blend"), load_ui=False, use_scripts=False)
    except RuntimeError as exc:
        raise RuntimeError("Blender could not open this project. Select the same Blender version in Windows Rendash Setup and resubmit. " + str(exc)) from exc
    scene = bpy.context.scene
    problem = scene_problem(scene, options["device"])
    if problem:
        raise RuntimeError(problem)
    for other in bpy.data.scenes:
        if other != scene and compositor_writes_files(other):
            raise RuntimeError(f"Scene '{other.name}' has Compositor File Output nodes. Disable those nodes and submit again.")
    resources = json.loads((project / "resources.json").read_text(encoding="utf-8"))
    allowed = {(project / asset["path"]).resolve() for asset in resources["assets"]}
    asset_root = (project / "assets").resolve()
    for path in allowed:
        if not path.is_relative_to(asset_root) or not path.is_file() or path.is_symlink():
            raise RuntimeError("Missing or invalid uploaded texture resource: " + str(path))
    remaining = [path for path in external_paths() if Path(path).resolve() not in allowed]
    if remaining:
        raise RuntimeError("External resources were not included in this task: " + "; ".join(remaining[:6]))
    event(detail="Verified %d uploaded texture resources" % len(allowed))
    if allowed:
        # Re-run the same sequence/offset checks for the new frame range.
        for _, _, files in collect_media(scene, lambda *_: None, options):
            if any(source.resolve() not in allowed for source, _ in files):
                raise RuntimeError("Undeclared texture. Submit a fresh project.")
    mode = options["device"]
    selected = []
    if scene.render.engine == "CYCLES":
        gpu = mode == "GPU" or (mode == "PROJECT" and scene.cycles.device == "GPU")
        if gpu:
            if options["gpu_backend"] == "NONE":
                raise RuntimeError("Rendash found no supported Cycles GPU on the node. Choose CPU (Cycles), or update the Windows GPU driver and restart the node.")
            prefs = bpy.context.preferences.addons["cycles"].preferences
            try:
                prefs.compute_device_type = options["gpu_backend"]
            except TypeError as exc:
                raise RuntimeError(options["gpu_backend"] + " is unavailable in this Blender build. Check the node GPU backend and Blender installation.") from exc
            prefs.get_devices()
            for d in prefs.devices:
                d.use = d.type == options["gpu_backend"]
                if d.use:
                    selected.append({"name": d.name, "type": d.type})
            if not selected:
                raise RuntimeError("No compatible " + options["gpu_backend"] + " GPU found. Update the driver or choose CPU.")
            scene.cycles.device = "GPU"
        else:
            scene.cycles.device = "CPU"
            selected = [{"name": "CPU", "type": "CPU"}]
    elif mode == "CPU":
        raise RuntimeError("CPU mode applies to Cycles. Eevee and Workbench require graphics hardware.")
    else:
        # Eevee's actual graphics adapter is selected by Blender/OS, not Cycles.
        selected = [{"name": "Blender graphics device (not verified by Rendash)", "type": "GRAPHICS"}]
    event(engine=scene.render.engine, devices=selected, blender_version=bpy.app.version_string)
    output = Path(sys.argv[sys.argv.index("--") + 2])
    # Persist the original frame selection in the submission, never rely on a file's
    # current scene changing later. Static output preserves the saved image format.
    expected = frames(options)
    plan = json.loads((job_dir / "plan.json").read_text(encoding="utf8"))["missing"]
    total = len(expected)
    for index, frame in enumerate(plan, total-len(plan)):
        if frame not in expected:
            raise RuntimeError("Invalid frame plan.")
        save(job_dir / "attempt.json", {"frame":frame})
        scene.frame_set(frame)
        stem = "frame_%06d" % frame
        # Publish each image only after Blender closes a non-empty file. A stopped
        # write can leave a hidden staging file, never a partial result frame.
        scene.render.filepath = str(output / (".rendash-writing-" + uuid.uuid4().hex + "-" + stem))
        scene.render.use_file_extension = True
        extension = scene.render.file_extension
        pending = Path(scene.render.filepath + extension)
        final = output / (stem + extension)
        if final.exists() or final.is_symlink():
            raise RuntimeError("Move the unknown file " + final.name + " and retry.")
        event(progress=index / total, current_frame=frame, detail=f"Rendering frame {frame}")
        try:
            result = bpy.ops.render.render(write_still=True)
            if "FINISHED" not in result or not pending.is_file() or not pending.stat().st_size:
                raise RuntimeError("Blender did not finish writing the image.")
            fmt = scene.render.image_settings.file_format
            # Open the saved file through Blender's decoder, including EXR/JPEG.
            image = bpy.data.images.load(str(pending), check_existing=False)
            try:
                dimensions = tuple(image.size)
                if min(dimensions) <= 0 or (image.file_format != fmt and
                        {image.file_format,fmt} not in ({"OPEN_EXR","OPEN_EXR_MULTILAYER"},{"TARGA","TARGA_RAW"})):
                    raise RuntimeError("Image format or dimensions do not match the scene.")
                r = scene.render
                if not (r.use_border and r.use_crop_to_border):
                    expected_size = tuple(max(1, n*r.resolution_percentage//100) for n in (r.resolution_x,r.resolution_y))
                    if dimensions != expected_size:
                        raise RuntimeError("Unexpected output resolution.")
            finally:
                bpy.data.images.remove(image)
            publish(job_dir, output, options, frame, pending, final, fmt, dimensions)
        except (RuntimeError, OSError) as exc:
            raise RuntimeError(f"Frame {frame} failed in {output}. Check the render log, output drive, free space and write access, then click Render missing frames. {exc}") from exc
        event(progress=(index + 1) / total, saved_frames=index + 1, detail=f"Saved {final.name}")


try:
    root = Path(sys.argv[sys.argv.index("--")+1]).resolve().parent
    with exclusive(root / "renderer.lock"):
        main()
except Exception as exc:
    event(error=str(exc))
    raise
