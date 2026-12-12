"""Render dependency paths, excluding local datablocks' import provenance."""
from collections import Counter
import os

import bpy


def external_paths():
    # An appended datablock is stored in the project. Its weak reference records
    # the source library for future asset reuse, not a render-time dependency.
    # Count occurrences instead of excluding filenames: another real dependency
    # may reference exactly the same path and must still be checked.
    provenance = Counter()
    for block in bpy.data.user_map():
        reference = block.library_weak_reference
        if block.library is None and reference and reference.filepath:
            path = bpy.path.abspath(reference.filepath)
            provenance[os.path.normcase(os.path.normpath(path))] += 1
    # Blender 4.4's actual behavior: packed=False skips packed resources.
    # Some API docstrings describe this argument in the opposite direction.
    dependencies = set()
    for path in bpy.utils.blend_paths(absolute=True, packed=False):
        path = os.path.normpath(path)
        key = os.path.normcase(path)
        if provenance[key]:
            provenance[key] -= 1
            continue
        dependencies.add(path)
    return sorted(dependencies)
