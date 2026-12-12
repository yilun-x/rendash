"""Create a tiny Cycles scene with an external image for integration tests."""
import sys
from pathlib import Path
import bpy

root = Path(sys.argv[sys.argv.index("--") + 1])
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.device = "CPU"
scene.cycles.samples = 1
scene.render.resolution_x = 32
scene.render.resolution_y = 32
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.frame_start, scene.frame_end, scene.frame_step = 1, 2, 1
scene.render.filepath = "/should-never-be-written/out"
image = bpy.data.images.new("External texture", width=2, height=2)
image.filepath_raw = str(root / "texture.png")
image.file_format = "PNG"
image.save()
material = bpy.data.materials.new("Packed Material")
material.use_nodes = True
node = material.node_tree.nodes.new("ShaderNodeTexImage")
node.image = image
material.node_tree.links.new(node.outputs["Color"], material.node_tree.nodes.get("Principled BSDF").inputs["Base Color"])
bpy.data.objects["Cube"].data.materials.append(material)
bpy.ops.wm.save_as_mainfile(filepath=str(root / "original.blend"), compress=False)
image.filepath = "//texture.png"
bpy.ops.wm.save_as_mainfile(filepath=str(root / "original.blend"), compress=False)
original_path = bpy.data.filepath
(root / "staging").mkdir(exist_ok=True)
bpy.ops.wm.save_as_mainfile(filepath=str(root / "staging/snapshot.blend"), copy=True, relative_remap=True, compress=False)
assert bpy.data.filepath == original_path
assert not image.packed_file
print("RENDASH_FIXTURE_OK")
