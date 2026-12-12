"""An appended Smooth by Angle whose original library no longer exists."""
from pathlib import Path
import shutil
import sys

import bpy

root = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
linked = "LINKED" in sys.argv[sys.argv.index("--") + 2:]
origin = root / "Program Files/Blender Foundation/Blender 4.4/4.4/datafiles/assets/geometry_nodes/smooth_by_angle.blend"
origin.parent.mkdir(parents=True)
essential = Path(bpy.utils.resource_path("LOCAL")) / "datafiles/assets/geometry_nodes/smooth_by_angle.blend"
if not essential.is_file():
    essential = Path(bpy.utils.resource_path("LOCAL")) / "datafiles/assets/nodes/geometry_nodes_essentials.blend"
shutil.copy2(essential, origin)
with bpy.data.libraries.load(str(origin), link=linked) as (_, loaded):
    loaded.node_groups = ["Smooth by Angle"]
group = loaded.node_groups[0]
modifier = bpy.data.objects["Cube"].modifiers.new("Smooth by Angle", "NODES")
modifier.node_group = group
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 1
scene.render.resolution_x = 32
scene.render.resolution_y = 32
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.frame_end = 3
bpy.ops.wm.save_as_mainfile(filepath=str(root / "original.blend"), compress=False)
bpy.ops.wm.open_mainfile(filepath=str(root / "original.blend"), load_ui=False, use_scripts=False)
if not linked:
    assert not bpy.data.libraries
    assert bpy.data.node_groups["Smooth by Angle"].library is None
    assert bpy.data.node_groups["Smooth by Angle"].library_weak_reference
(root / "staging").mkdir()
bpy.ops.wm.save_as_mainfile(filepath=str(root / "staging/snapshot.blend"), copy=True, relative_remap=True, compress=False)
origin.unlink()
assert not origin.exists()
print("RENDASH_ASSET_FIXTURE_OK", "LINKED" if linked else "APPENDED")
