"""Inspect packaged nodes and ensure same-path real resources stay visible."""
import os
from pathlib import Path
import sys

import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "addon/rendash/scripts"))
from resources import external_paths

path = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False)
group = bpy.data.node_groups["Smooth by Angle"]
assert group.library is None
assert len(group.nodes) > 1
assert bpy.data.objects["Cube"].modifiers["Smooth by Angle"].node_group == group
assert not external_paths(), external_paths()
reference = group.library_weak_reference
origin = os.path.normpath(bpy.path.abspath(reference.filepath))
assert not Path(origin).is_file()
assert origin in [os.path.normpath(p) for p in bpy.utils.blend_paths(absolute=True, packed=False)]
# If a real missing image has exactly the same path as import metadata,
# subtracting the metadata occurrence must still leave the missing dependency.
image = bpy.data.images.new("Actual external dependency", width=2, height=2)
image.source = "FILE"
image.filepath = reference.filepath
assert origin in external_paths(), external_paths()
bpy.data.images.remove(image)
assert not external_paths(), external_paths()
# Ensure real links are not classified as local append provenance.
assert not bpy.data.libraries
print("RENDASH_ASSET_CHECK_OK")
