"""Compare decoded pixels, not PNG metadata that changes on every frame."""
import array
import hashlib
import sys

import bpy

hashes = []
for path in sys.argv[sys.argv.index("--") + 1:]:
    image = bpy.data.images.load(path, check_existing=False)
    pixels = array.array("f", image.pixels[:])
    hashes.append(hashlib.sha256(pixels.tobytes()).hexdigest())
    bpy.data.images.remove(image)
assert len(set(hashes)) > 1, "Texture did not change between rendered frames"
print("RENDASH_MEDIA_PIXELS_OK", hashes)
