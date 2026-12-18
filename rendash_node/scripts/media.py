"""Collect texture media without changing the user's original project."""
import os
import re
from pathlib import Path

import bpy

MAX_ASSETS = 100000


def scene_dependencies(scene):
    # user_map accounts for embedded node trees, linked node groups, worlds,
    # compositor references and instanced collections as well as material slots.
    dependencies = {}
    for dependency, users in bpy.data.user_map().items():
        for user in users:
            dependencies.setdefault(user, set()).add(dependency)
    used, pending = set(), [scene]
    while pending:
        item = pending.pop()
        if item not in used:
            used.add(item)
            pending.extend(dependencies.get(item, ()))
    return used


def image_users(used, image):
    seen = set()
    for block in used:
        tree = block if isinstance(block, bpy.types.NodeTree) else getattr(block, "node_tree", None)
        owners = list(tree.nodes) if tree else []
        owners.append(block)
        for owner in owners:
            user = getattr(owner, "image_user", None)
            if getattr(owner, "image", None) == image and user and user.as_pointer() not in seen:
                seen.add(user.as_pointer())
                yield user


def collect_media(scene, report, options):
    used = scene_dependencies(scene)
    # Discard unused images only in this disposable snapshot. Otherwise pack_all
    # tries to read missing textures belonging to unused materials/other scenes.
    for image in list(bpy.data.images):
        if image not in used and image.source in {"FILE", "TILED", "SEQUENCE", "MOVIE"}:
            bpy.data.images.remove(image)
    media = []
    for image in bpy.data.images:
        if image.source not in {"SEQUENCE", "MOVIE"}:
            continue
        path = Path(os.path.normpath(bpy.path.abspath(image.filepath, library=image.library)))
        report("Checking texture: " + image.name)
        if not path.is_file():
            raise RuntimeError("Missing resources: %s (%s)" % (image.name, path))
        extension = path.suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", extension):
            raise RuntimeError("Texture needs a standard file extension: " + str(path))
        directory = "assets/image%06d/" % len(media)
        if image.source == "MOVIE":
            files = [(path, directory + "movie" + extension)]
            entry = files[0][1]
        else:
            match = re.fullmatch(r"(.*?)([0-9]+)(\.[^.]+)", path.name)
            if not match:
                raise RuntimeError("Image sequence must use numbered filenames: %s (%s)" % (image.name, path))
            prefix, digits, suffix = match.groups()
            pattern = re.compile(re.escape(prefix) + r"([0-9]{%d})" % len(digits) + re.escape(suffix))
            frames = []
            for candidate in path.parent.iterdir():
                found = pattern.fullmatch(candidate.name)
                if found and candidate.is_file():
                    frames.append((int(found[1]), candidate, found[1]))
                    if len(frames) > MAX_ASSETS:
                        raise RuntimeError("Too many image sequence files (limit 100,000): " + image.name)
            frames.sort()
            for before, after in zip(frames, frames[1:]):
                if after[0] != before[0] + 1:
                    raise RuntimeError("Missing resources: image sequence '%s' is missing frame %s between %s and %s" %
                                       (image.name, before[0] + 1, before[1].name, after[1].name))
            # Full matching sequence, including frames outside the render range:
            # ImageUser offsets, cyclic playback and nested node groups stay valid.
            files = [(source, directory + "frame" + number + extension) for _, source, number in frames]
            entry = directory + "frame" + digits + extension
            available = {number for number, _, _ in frames}
            render_frames = (range(options["frame_start"], options["frame_end"] + 1, options.get("frame_step", 1))
                             if options.get("kind") == "ANIMATION" else [options.get("frame", scene.frame_current)])
            for user in image_users(used, image):
                # Blender 4.4 BKE_image_user_frame_get: clamp/cycle in ImageUser
                # space, then apply the offset. Preserve all ImageUser settings.
                duration = user.frame_duration
                if duration <= 0:
                    continue
                for frame in render_frames:
                    number = frame - user.frame_start + 1
                    if user.use_cyclic:
                        number = (number - 1) % duration + 1
                    else:
                        number = max(0, min(number, duration))
                    number += user.frame_offset
                    if number not in available:
                        missing = prefix + str(number).zfill(len(digits)) + suffix
                        raise RuntimeError("Missing resources: sequence '%s' needs %s for render frame %s. Check Image Texture Frames/Start/Offset." %
                                           (image.name, missing, frame))
        media.append((image, entry, files))
    if sum(len(files) for _, _, files in media) > MAX_ASSETS:
        raise RuntimeError("Too many external texture files (limit 100,000).")
    return media
