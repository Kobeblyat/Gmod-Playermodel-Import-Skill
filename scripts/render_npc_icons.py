#!/usr/bin/env python3
"""Automated 512x512 Friendly & Hostile NPC Spawnmenu UI Icon Generator (v2.0).

Renders clean, distinctive 512x512 PNG icons directly from a rigged or clean
Blender character file using balanced 3-point EEVEE SUN studio lighting:
  - Friendly NPC icon (npc_<id>_friendly.png): crisp vibrant green gradient
    backdrop + soft green rim highlight + welcoming 3/4 bust framing.
  - Hostile NPC icon  (npc_<id>_hostile.png): dramatic crimson red gradient
    backdrop + intense red rim highlight + imposing slight low-angle bust framing.

v2.0 improvements:
  - Balanced SUN lighting prevents overexposure on pale/anime faces & white hair
    and works identically in Hammer Units (~70 HU) or meters (~1.77 m).
  - Hard alphatest clip (>0.35) on hair/beard/eyelash materials prevents neon
    green/red backdrop & rim bleed through hair/beard cards.
  - Supports both single merged meshes and multi-mesh characters.
  - Uses PID-isolated temporary render files so parallel workers never collide.

Usage:
  blender --background --python render_npc_icons.py -- \
    --blend path/to/rigged.blend \
    --out-dir path/to/addon/materials/entities \
    --npc-id ajax
"""

import argparse
import os
import re
import struct
import sys

import bpy
import numpy as np
from mathutils import Vector


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description="Render 512x512 GMod Friendly/Hostile NPC UI icons.")
    p.add_argument("--blend", required=True, help="Path to .blend containing the character mesh(es)")
    p.add_argument("--mesh", default="", help="Optional single mesh name (renders all visible meshes if omitted)")
    p.add_argument("--out-dir", required=True, help="Output directory (e.g. addon/materials/entities)")
    p.add_argument("--npc-id", required=True, help="Short lowercase ID (produces npc_<id>_friendly.png & _hostile.png)")
    p.add_argument("--size", type=int, default=512, help="Square PNG icon size (power-of-two, default 512)")
    p.add_argument("--bust-frac", type=float, default=0.56, help="Vertical fraction from top to show (0.50-0.75)")
    p.add_argument("--alpha-clip", type=float, default=0.35, help="Hard alpha clip for hair/beard cards (default 0.35)")
    return p.parse_args(argv)


def pick_mesh_objs(name_hint):
    if name_hint and name_hint in bpy.data.objects and bpy.data.objects[name_hint].type == "MESH":
        return [bpy.data.objects[name_hint]]
    meshes = [o for o in bpy.data.objects if o.type == "MESH" and not o.hide_viewport and not o.hide_render]
    if not meshes:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError("No MESH object found in blend file")
    return meshes


def get_combined_world_bbox(objs):
    deps = bpy.context.evaluated_depsgraph_get()
    xs, ys, zs = [], [], []
    for obj in objs:
        eval_obj = obj.evaluated_get(deps)
        me = eval_obj.to_mesh()
        mw = obj.matrix_world
        for v in me.vertices:
            p = mw @ v.co
            xs.append(p.x)
            ys.append(p.y)
            zs.append(p.z)
        eval_obj.to_mesh_clear()
    return Vector((min(xs), min(ys), min(zs))), Vector((max(xs), max(ys), max(zs)))


def harden_hair_beard_alpha(objs, clip_thresh=0.35):
    """Apply hard alphatest clip (>clip_thresh) to hair/beard/eyelash materials to prevent backdrop bleed."""
    seen = set()
    hair_re = re.compile(r"hair|beard|eyelash|eyebrow|lash|brow", re.I)
    cap_re = re.compile(r"cap|hat|helmet", re.I)
    for obj in objs:
        for slot in obj.material_slots:
            mat = slot.material
            if not mat or mat.name in seen or not mat.node_tree:
                continue
            seen.add(mat.name)
            if not hair_re.search(mat.name) or cap_re.search(mat.name):
                continue
            nt = mat.node_tree
            bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
            if not bsdf or "Alpha" not in bsdf.inputs or not bsdf.inputs["Alpha"].is_linked:
                continue
            link = bsdf.inputs["Alpha"].links[0]
            if link.from_node.type == "MATH" and link.from_node.operation == "GREATER_THAN":
                continue
            from_sock = link.from_socket
            nt.links.remove(link)
            gt = nt.nodes.new("ShaderNodeMath")
            gt.operation = "GREATER_THAN"
            gt.inputs[1].default_value = clip_thresh
            nt.links.new(from_sock, gt.inputs[0])
            nt.links.new(gt.outputs["Value"], bsdf.inputs["Alpha"])


def make_gradient_bg(size, top_rgb, bot_rgb, vignette=0.22):
    """Generate clean radial-vignetted vertical gradient RGBA background array (H, W, 4)."""
    yy = np.linspace(0.0, 1.0, size, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, size, dtype=np.float32)[None, :]
    yr = (yy - 0.5) * 2.0
    rad = np.sqrt(xx * xx + yr * yr)
    vig = np.clip(1.0 - vignette * (rad ** 1.8), 0.55, 1.0)

    grad = np.clip(yy ** 0.85, 0.0, 1.0)
    bg = np.zeros((size, size, 4), dtype=np.float32)
    for c in range(3):
        bg[:, :, c] = (bot_rgb[c] * (1.0 - grad) + top_rgb[c] * grad) * vig
    bg[:, :, 3] = 1.0
    return bg


def composite_icon(fg_rgba, bg_rgba, border_rgb, border_px=10):
    """Alpha-composite rendered character onto faction backdrop + crisp faction border bar."""
    a = np.clip(fg_rgba[:, :, 3:4], 0.0, 1.0)
    out = fg_rgba[:, :, :3] * a + bg_rgba[:, :, :3] * (1.0 - a)

    h, w, _ = out.shape
    b = max(4, int(border_px))
    col = np.array(border_rgb, dtype=np.float32)[None, None, :]
    out[: b + 4, :, :] = out[: b + 4, :, :] * 0.25 + col * 0.75
    out[h - b :, :, :] = out[h - b :, :, :] * 0.35 + col * 0.65
    out[:, :b, :] = out[:, :b, :] * 0.35 + col * 0.65
    out[:, w - b :, :] = out[:, w - b :, :] * 0.35 + col * 0.65

    rgba = np.ones((h, w, 4), dtype=np.float32)
    rgba[:, :, :3] = np.clip(out, 0.0, 1.0)
    return rgba


def main():
    args = parse_args()
    os.makedirs(args.out_dir, exist_ok=True)

    bpy.ops.wm.open_mainfile(filepath=args.blend)
    bpy.app.handlers.depsgraph_update_post.clear()

    # Remove existing cameras/lights for deterministic studio lighting
    for o in list(bpy.data.objects):
        if o.type in ("CAMERA", "LIGHT"):
            bpy.data.objects.remove(o, do_unlink=True)

    char_objs = pick_mesh_objs(args.mesh)
    char_set = set(char_objs)
    for o in bpy.data.objects:
        if o.type == "MESH":
            o.hide_render = o not in char_set

    if args.alpha_clip > 0.0:
        harden_hair_beard_alpha(char_objs, clip_thresh=args.alpha_clip)

    vmin, vmax = get_combined_world_bbox(char_objs)
    height = max(vmax.z - vmin.z, 1e-3)
    width = max(vmax.x - vmin.x, 1e-3)
    cx = 0.5 * (vmin.x + vmax.x)
    cy = 0.5 * (vmin.y + vmax.y)

    # Frame upper-body / bust portrait: focus on upper ~56% (head + chest + shoulders)
    focus_z = vmax.z - height * (args.bust_frac * 0.48)
    ortho_scale = max(height * args.bust_frac * 1.08, width * 0.82)
    dist = height * 2.4

    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = args.size
    scene.render.resolution_y = args.size
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.view_settings.view_transform = "Standard"

    # Neutral soft ambient world
    if scene.world is None:
        scene.world = bpy.data.worlds.new("IconWorld")
    nt = scene.world.node_tree
    nt.nodes.clear()
    wbg = nt.nodes.new("ShaderNodeBackground")
    wbg.inputs[0].default_value = (0.36, 0.38, 0.42, 1.0)
    wbg.inputs[1].default_value = 0.55
    wout = nt.nodes.new("ShaderNodeOutputWorld")
    nt.links.new(wbg.outputs[0], wout.inputs[0])

    # Balanced 3-point SUN lighting (scale-independent, avoids overexposure on pale/anime faces)
    tgt = Vector((cx, cy, focus_z))

    def make_sun(name, from_dir, energy, color):
        ld = bpy.data.lights.new(name, "SUN")
        ld.energy = energy
        ld.color = color
        ld.angle = 0.35
        lo = bpy.data.objects.new(name, ld)
        scene.collection.objects.link(lo)
        lo.location = tgt + Vector(from_dir) * height
        lo.rotation_euler = (tgt - lo.location).to_track_quat("-Z", "Y").to_euler()
        return lo

    make_sun("KeySun", (0.7, -1.2, 0.9), 2.1, (1.0, 0.98, 0.96))
    make_sun("FillSun", (-1.1, -0.9, 0.3), 0.95, (0.90, 0.95, 1.0))
    rim_l = make_sun("RimSun", (0.0, 1.3, 0.55), 1.35, (0.30, 1.0, 0.48))

    cam_d = bpy.data.cameras.new("IconCam")
    cam_d.type = "ORTHO"
    cam_d.ortho_scale = ortho_scale
    cam_o = bpy.data.objects.new("IconCam", cam_d)
    scene.collection.objects.link(cam_o)
    scene.camera = cam_o

    configs = [
        {
            "filename": f"npc_{args.npc_id}_friendly.png",
            "cam_offset": Vector((height * 0.35, -dist, height * 0.08)),
            "rim_color": (0.28, 1.0, 0.48),
            "bg_top": (0.10, 0.72, 0.30),
            "bg_bot": (0.04, 0.28, 0.14),
            "border": (0.18, 0.92, 0.42),
        },
        {
            "filename": f"npc_{args.npc_id}_hostile.png",
            "cam_offset": Vector((-height * 0.42, -dist, -height * 0.12)),
            "rim_color": (1.0, 0.18, 0.16),
            "bg_top": (0.86, 0.12, 0.12),
            "bg_bot": (0.26, 0.03, 0.05),
            "border": (0.96, 0.20, 0.18),
        },
    ]

    tmp_fg = os.path.join(args.out_dir, f"_tmp_icon_fg_{os.getpid()}.png")
    try:
        for cfg in configs:
            rim_l.data.color = cfg["rim_color"]
            cam_o.location = tgt + cfg["cam_offset"]
            cam_o.rotation_euler = (tgt - cam_o.location).to_track_quat("-Z", "Y").to_euler()
            scene.render.filepath = tmp_fg
            bpy.ops.render.render(write_still=True)

            fg_img = bpy.data.images.load(tmp_fg, check_existing=False)
            fg_arr = np.empty(args.size * args.size * 4, dtype=np.float32)
            fg_img.pixels.foreach_get(fg_arr)
            bpy.data.images.remove(fg_img)
            fg_arr = fg_arr.reshape((args.size, args.size, 4))

            bg_arr = make_gradient_bg(args.size, cfg["bg_top"], cfg["bg_bot"])
            comp = composite_icon(fg_arr, bg_arr, cfg["border"], border_px=max(6, args.size // 48))

            out_path = os.path.join(args.out_dir, cfg["filename"])
            out_img = bpy.data.images.new(cfg["filename"], width=args.size, height=args.size, alpha=False)
            out_img.pixels.foreach_set(comp.ravel())
            out_img.filepath_raw = out_path
            out_img.file_format = "PNG"
            out_img.save()
            bpy.data.images.remove(out_img)

            with open(out_path, "rb") as f:
                hdr = f.read(26)
            w, h = struct.unpack(">II", hdr[16:24])
            print(f"ICON OK: {out_path} ({w}x{h}, {os.path.getsize(out_path):,} bytes)")
    finally:
        if os.path.exists(tmp_fg):
            os.remove(tmp_fg)


if __name__ == "__main__":
    main()
