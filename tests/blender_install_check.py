"""Install the actual distribution ZIP into an isolated Blender user directory."""
import os
import sys
from pathlib import Path
import bpy
import addon_utils

archive = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
scripts = Path(os.environ["BLENDER_USER_SCRIPTS"]).resolve()
assert Path(bpy.utils.user_resource("SCRIPTS")).resolve() == scripts
result = bpy.ops.preferences.addon_install(filepath=str(archive))
assert result == {"FINISHED"}, result
addon_utils.enable("rendash", default_set=True)
assert "rendash" in bpy.context.preferences.addons
assert bpy.context.preferences.addons["rendash"].preferences.port == 9486
import rendash
assert rendash.bl_info["version"] == (0,4,0)
assert (scripts / "addons/rendash/scripts/resources.py").is_file()
assert (scripts / "addons/rendash/transfers.py").is_file()
assert bpy.ops.rendash.more.get_rna_type() and bpy.ops.rendash.transfer.get_rna_type()
addon_utils.disable("rendash", default_set=True)
print("RENDASH_ZIP_INSTALL_OK")
