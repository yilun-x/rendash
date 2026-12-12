"""Small visible sequence/movie texture, plus unrelated missing image data."""
import sys
from pathlib import Path

import bpy

root = Path(sys.argv[sys.argv.index("--") + 1])
kind = sys.argv[sys.argv.index("--") + 2]
root.mkdir(parents=True, exist_ok=True)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 1
scene.render.resolution_x = 32
scene.render.resolution_y = 32
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.frame_start, scene.frame_end = 1, 3
if kind == "SEQUENCE":
    folder = root / "original media"
    folder.mkdir(exist_ok=True)
    for number, color in enumerate(((1, 0, 0, 1), (0, 1, 0, 1), (0, 0, 1, 1)), 1):
        image = bpy.data.images.new("Frame", width=2, height=2)
        image.pixels = list(color) * 4
        image.filepath_raw = str(folder / ("sticker_%04d.png" % number))
        image.file_format = "PNG"
        image.save()
        bpy.data.images.remove(image)
    # Matching names with different digit widths or extensions are not included.
    (folder / "sticker_99999.png").write_bytes(b"unrelated")
    (folder / "notes.txt").write_text("Do not upload unrelated directory content")
    path = folder / "sticker_0001.png"
else:
    path = root / "texture movie.mp4"
image = bpy.data.images.load(str(path))
image.source = kind
material = bpy.data.materials.new("Animated sticker")
material.use_nodes = True
nodes = material.node_tree.nodes
nodes.clear()
output = nodes.new("ShaderNodeOutputMaterial")
emission = nodes.new("ShaderNodeEmission")
texture = nodes.new("ShaderNodeTexImage")
texture.image = image
texture.image_user.frame_duration = 3
texture.image_user.frame_start = 1
texture.image_user.use_auto_refresh = True
material.node_tree.links.new(texture.outputs["Color"], emission.inputs["Color"])
material.node_tree.links.new(emission.outputs[0], output.inputs["Surface"])
bpy.data.objects["Cube"].data.materials.clear()
bpy.data.objects["Cube"].data.materials.append(material)
# Orphan fake-user images and images used only by unused materials must not block.
for source in ("FILE", "SEQUENCE", "MOVIE"):
    unused = bpy.data.images.new("Unused missing " + source, width=2, height=2)
    unused.source = source
    unused.filepath = str(root / ("does-not-exist-0001.png" if source != "MOVIE" else "missing.mp4"))
    unused.use_fake_user = True
    orphan = bpy.data.materials.new("Unused material " + source)
    orphan.use_nodes = True
    orphan.use_fake_user = True
    orphan.node_tree.nodes.new("ShaderNodeTexImage").image = unused
bpy.ops.wm.save_as_mainfile(filepath=str(root / "original.blend"), compress=False)
(root / "staging").mkdir(exist_ok=True)
bpy.ops.wm.save_as_mainfile(filepath=str(root / "staging/snapshot.blend"), copy=True, relative_remap=True, compress=False)
print("RENDASH_MEDIA_FIXTURE_OK", kind)
