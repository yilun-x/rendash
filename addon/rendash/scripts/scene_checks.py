"""Scene checks shared by the Blender client and the render node."""


def scene_problem(scene, device="PROJECT"):
    render = scene.render
    if not scene.camera:
        return "This scene has no active camera. Add or select a camera, set it as the scene camera, and try again."
    if render.engine not in {"CYCLES", "BLENDER_EEVEE_NEXT", "BLENDER_EEVEE", "BLENDER_WORKBENCH"}:
        return "This render engine is unsupported. Choose Cycles, Eevee, or Workbench in Render Properties."
    if device == "CPU" and render.engine != "CYCLES":
        return "CPU rendering requires Cycles. Choose Project Settings in Rendash or switch the scene to Cycles."
    if render.is_movie_format or getattr(render.image_settings, "media_type", None) == "VIDEO":
        return "Choose PNG or OpenEXR in Output Properties. Rendash renders animations as image sequences."
    if render.use_multiview:
        return "Turn off Stereoscopy / Multi-View in Output Properties and try again."
    editor = scene.sequence_editor
    if editor and getattr(editor, "strips_all", getattr(editor, "sequences_all", ())):
        return "This scene has Video Sequencer strips. Submit a scene without strips or render the edit in Blender."
    if compositor_writes_files(scene):
        return "Disable File Output nodes in the Compositor, or turn off Compositing in Output Properties. Rendash saves the main render automatically."
    return ""


def compositor_writes_files(scene):
    if not scene.render.use_compositing:
        return False
    if hasattr(scene, "compositor_effects"):
        trees = [effect.node_group for effect in scene.compositor_effects if effect.enable_for_render]
    elif hasattr(scene, "compositing_node_group"):
        trees = [scene.compositing_node_group]
    else:
        trees = [scene.node_tree] if scene.use_nodes else []
    seen = set()
    while trees:
        tree = trees.pop()
        if not tree or tree in seen:
            continue
        seen.add(tree)
        for node in tree.nodes:
            if node.bl_idname == "CompositorNodeOutputFile":
                return True
            if node.type == "GROUP":
                trees.append(node.node_tree)
    return False
