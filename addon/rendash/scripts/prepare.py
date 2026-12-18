"""Pack a disposable snapshot in a separate Blender process."""
import hashlib
import shutil
import json
import os
import time
import sys
import zipfile
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from resources import external_paths
from media import collect_media
from scene_checks import scene_problem


def progress(title, **values):
    print("RENDASH_PREPARE_PROGRESS " + json.dumps({"stage": "PACKING", "title": title,
                                                 "fraction": None, **values}), flush=True)


def main():
    arguments = sys.argv[sys.argv.index("--") + 1:]
    snapshot, archive_path = arguments[:2]
    options = json.loads(arguments[2]) if len(arguments) > 2 else {}
    progress("Opening project snapshot")
    bpy.ops.wm.open_mainfile(filepath=snapshot, load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    progress("Checking project resources")
    problem = scene_problem(scene, options.get("device", "PROJECT"))
    if problem:
        raise RuntimeError(problem)
    if bpy.data.libraries:
        raise RuntimeError("Linked libraries are not supported yet. Make linked data local before submitting.")
    media = collect_media(scene, progress, options)
    if bpy.data.movieclips or bpy.data.cache_files or bpy.data.volumes:
        raise RuntimeError("Movie clips, geometry caches and volumes are not supported by automatic packaging.")
    for obj in bpy.data.objects:
        for mod in obj.modifiers:
            if mod.type in {"FLUID", "CLOTH", "SOFT_BODY", "MESH_CACHE", "MESH_SEQUENCE_CACHE"}:
                raise RuntimeError("Simulation/cache modifiers require manual baking and transfer, which is not supported yet: " + obj.name)
            if mod.type == "NODES" and getattr(mod, "bakes", None):
                raise RuntimeError("Geometry Nodes simulation bakes are not supported yet: " + obj.name)
        if obj.particle_systems:
            raise RuntimeError("Particle caches are not supported by automatic packaging: " + obj.name)
    if any(sc.rigidbody_world for sc in bpy.data.scenes):
        raise RuntimeError("Rigid body caches are not supported by automatic packaging.")
    # Missing files must fail before pack_all, whose operator can otherwise report
    # warnings while packing only part of a project.
    missing = [p for p in external_paths() if p and not Path(p).is_file()]
    if missing:
        raise RuntimeError("Missing resources: " + "; ".join(missing[:8]) + ". In Blender, use File > External Data > Find Missing Files, then retry.")
    sources = [(source, target) for _, _, files in media for source, target in files]
    sizes = {target: source.stat().st_size for source, target in sources}
    resource_bytes = sum(sizes.values())
    summary = "%d external texture files · %.1f MiB" % (len(sources), resource_bytes / 1024 ** 2)
    progress("Collecting " + summary, resource_count=len(sources), resource_bytes=resource_bytes)
    progress("Packing static textures and other resources")
    bpy.ops.file.pack_all()
    external_media = {str(source.resolve()) for image, _, _ in media
                      for source in [Path(os.path.normpath(bpy.path.abspath(image.filepath)))]}
    unpacked = [path for path in external_paths() if str(Path(path).resolve()) not in external_media]
    if unpacked:
        raise RuntimeError("These resources cannot be packed: " + "; ".join(unpacked[:8]))
    for image, target, _ in media:
        image.filepath = "//" + target
    project = Path(snapshot).parent / "project.blend"
    progress("Saving project with portable resource paths")
    bpy.ops.wm.save_as_mainfile(filepath=str(project), check_existing=False, compress=False)
    manifest = {"schema": 2 if sources else 1, "blender_version": bpy.app.version_string,
                "scene": scene.name, "engine": scene.render.engine}
    # Stream each asset directly from disk. No second local copy of large movies.
    sources.insert(0, (project, "project.blend"))
    sizes["project.blend"] = project.stat().st_size
    total = sum(sizes.values())
    if shutil.disk_usage(Path(archive_path).parent).free < total + 64 * 1024**2:
        raise RuntimeError("Not enough space for the package. Free space on the Blender preferences drive and retry.")
    written, last_report = 0, 0
    assets = []
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for source, target in sources:
            before = source.stat()
            digest, count = hashlib.sha256(), 0
            title = "Creating upload package: " + (source.name if target != "project.blend" else "project.blend")
            progress(title, fraction=written / max(1, total), bytes_done=written, bytes_total=total)
            with source.open("rb") as reader, archive.open(target, "w", force_zip64=True) as dest:
                while True:
                    block = reader.read(1024 * 1024)
                    if not block:
                        break
                    dest.write(block)
                    digest.update(block)
                    count += len(block)
                    written += len(block)
                    now = time.monotonic()
                    if now - last_report >= 0.2 or written == total:
                        progress(title, fraction=written / max(1, total), bytes_done=written, bytes_total=total)
                        last_report = now
            after = source.stat()
            if count != sizes[target] or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise RuntimeError("Resource changed during packaging; finish saving it and retry: " + str(source))
            if target != "project.blend":
                assets.append({"path": target, "size": count, "sha256": digest.hexdigest()})
        if assets:
            manifest["assets"] = assets
        archive.writestr("manifest.json", json.dumps(manifest))
    progress("Project package ready", fraction=1, bytes_done=written, bytes_total=total)
    print("RENDASH_PREPARED " + json.dumps({"schema": manifest["schema"], "resource_count": len(assets)}), flush=True)


try:
    main()
except Exception as exc:
    print("RENDASH_PREPARE_ERROR " + str(exc), flush=True)
    raise
