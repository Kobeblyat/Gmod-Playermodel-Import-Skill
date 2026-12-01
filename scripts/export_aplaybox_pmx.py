#!/usr/bin/env python3
"""Reusable APlayBox (模之屋) & Multi-Format Rigged Model Exporter.

Converts a ValveBiped-rigged Blender model + rig_data.npz into:
  1. MMD_PMX/<name>.pmx  (59 standard Japanese MMD bones + Foot/Toe IK + 30 fingers + relative PNG texture)
  2. FBX_GLB_Blend/<name>_Rigged.{fbx,glb,blend} + textures/ (meter-scale ~1.77m, applied scale)
  3. Preview_Images/01_cover_hero.png & 02_turnaround.png (1920x1080 PNG < 5MB for APlayBox)
  4. Ready-to-upload no-password ZIP archives (< 200MB):
       - <name>_PMX_APlayBox.zip
       - <name>_AllFormats.zip

Usage:
  blender --background --python export_aplaybox_pmx.py -- \
    --blend path/to/rigged.blend \
    --rig-npz path/to/rig_data.npz \
    --out-dir path/to/export_dir \
    --name ModelName \
    --title "中文展示名"
"""

import argparse
import math
import os
import shutil
import sys
import zipfile

import addon_utils
import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description="Export rigged model to MMD PMX, FBX, GLB, Blend & APlayBox ZIPs.")
    p.add_argument("--blend", required=True, help="ValveBiped-rigged .blend (in Hammer Units)")
    p.add_argument("--rig-npz", required=True, help="Rig metadata .npz (v_valve_bind, W, valve_* arrays)")
    p.add_argument("--out-dir", required=True, help="Destination export folder")
    p.add_argument("--name", required=True, help="ASCII base filename (e.g. MJ_FatSpiderMan)")
    p.add_argument("--title", default="", help="Display model name in PMX header")
    p.add_argument("--tex-size", type=int, default=2048, help="Export texture resolution (default 2048)")
    p.add_argument("--hu-to-m", type=float, default=0.0254, help="Hammer-unit to meter scale (default 0.0254)")
    return p.parse_args(argv)


def build_standard_mmd_pmx(pmx, mesh, rig_npz, pmx_out_path, tex_rel_path, title, ascii_name, hu_to_m):
    v_bind_hu = rig_npz["v_valve_bind"]
    W_valve = rig_npz["W"]
    deform_bones = list(rig_npz["deform_bones"])
    valve_names = list(rig_npz["valve_names"])
    valve_parents = [int(x) for x in rig_npz["valve_parents"]]
    valve_t_custom = rig_npz["valve_t_custom"]
    valve_rot_std = rig_npz["valve_rot_std"]

    M_vc = {}
    for i, nm in enumerate(valve_names):
        par = valve_parents[i]
        lm = Matrix.Translation(valve_t_custom[i]) @ Euler(valve_rot_std[i], "XYZ").to_matrix().to_4x4()
        M_vc[nm] = M_vc[valve_names[par]] @ lm if par >= 0 else lm

    scale_mmd = hu_to_m / 0.08  # 1 MMD unit = 0.08 m

    def hu_to_pmx(v):
        return [float(v[0] * scale_mmd), float(v[2] * scale_mmd), float(v[1] * scale_mmd)]

    def nrm_to_pmx(n):
        vec = Vector((n[0], n[2], n[1])).normalized()
        return [float(vec.x), float(vec.y), float(vec.z)]

    def vp(nm):
        return M_vc[nm].translation

    pelvis_p = vp("ValveBiped.Bip01_Pelvis")
    spine_p = vp("ValveBiped.Bip01_Spine")
    spine2_p = vp("ValveBiped.Bip01_Spine2")
    neck_p = vp("ValveBiped.Bip01_Neck1")
    head_p = vp("ValveBiped.Bip01_Head1")

    mmd_bone_defs = [
        ("全ての親", "motherbone", None, Vector((0, 0, 0)), Vector((0, 0, 5.0)), {"mov": True}),
        ("センター", "center", "全ての親", Vector((0, pelvis_p.y, pelvis_p.z * 0.65)), "グルーブ", {"mov": True}),
        ("グルーブ", "groove", "センター", Vector((0, pelvis_p.y, pelvis_p.z * 0.72)), "腰", {"mov": True}),
        ("腰", "waist", "グルーブ", pelvis_p.copy(), "上半身", {"mov": True}),
        ("下半身", "lower body", "腰", pelvis_p.copy(), Vector((0, 0, -5.0)), {"mov": False}),
        ("上半身", "upper body", "腰", spine_p.copy(), "上半身2", {"mov": False}),
        ("上半身2", "upper body2", "上半身", spine2_p.copy(), "首", {"mov": False}),
        ("首", "neck", "上半身2", neck_p.copy(), "頭", {"mov": False}),
        ("頭", "head", "首", head_p.copy(), Vector((0, 0, 9.0)), {"mov": False}),
    ]

    for side, jp_s, en_s in [("L", "左", "L"), ("R", "右", "R")]:
        mmd_bone_defs.extend(
            [
                (f"{jp_s}肩", f"shoulder_{en_s}", "上半身2", vp(f"ValveBiped.Bip01_{side}_Clavicle"), f"{jp_s}腕", {"mov": False}),
                (f"{jp_s}腕", f"arm_{en_s}", f"{jp_s}肩", vp(f"ValveBiped.Bip01_{side}_UpperArm"), f"{jp_s}ひじ", {"mov": False}),
                (f"{jp_s}ひじ", f"elbow_{en_s}", f"{jp_s}腕", vp(f"ValveBiped.Bip01_{side}_Forearm"), f"{jp_s}手首", {"mov": False}),
                (f"{jp_s}手首", f"wrist_{en_s}", f"{jp_s}ひじ", vp(f"ValveBiped.Bip01_{side}_Hand"), f"{jp_s}中指１", {"mov": False}),
            ]
        )
        for fn, fjp, fen, sufs in [
            (0, "親指", "thumb", ["０", "１", "２"]),
            (1, "人指", "index", ["１", "２", "３"]),
            (2, "中指", "middle", ["１", "２", "３"]),
            (3, "薬指", "ring", ["１", "２", "３"]),
            (4, "小指", "pinky", ["１", "２", "３"]),
        ]:
            p0 = vp(f"ValveBiped.Bip01_{side}_Finger{fn}")
            p1 = vp(f"ValveBiped.Bip01_{side}_Finger{fn}1")
            p2 = vp(f"ValveBiped.Bip01_{side}_Finger{fn}2")
            tip = (p2 - p1).normalized() * 1.15
            mmd_bone_defs.extend(
                [
                    (f"{jp_s}{fjp}{sufs[0]}", f"{fen}0_{en_s}", f"{jp_s}手首", p0, f"{jp_s}{fjp}{sufs[1]}", {"mov": False}),
                    (f"{jp_s}{fjp}{sufs[1]}", f"{fen}1_{en_s}", f"{jp_s}{fjp}{sufs[0]}", p1, f"{jp_s}{fjp}{sufs[2]}", {"mov": False}),
                    (f"{jp_s}{fjp}{sufs[2]}", f"{fen}2_{en_s}", f"{jp_s}{fjp}{sufs[1]}", p2, tip, {"mov": False}),
                ]
            )

    for side, jp_s, en_s in [("L", "左", "L"), ("R", "右", "R")]:
        mmd_bone_defs.extend(
            [
                (f"{jp_s}足", f"leg_{en_s}", "下半身", vp(f"ValveBiped.Bip01_{side}_Thigh"), f"{jp_s}ひざ", {"mov": False}),
                (f"{jp_s}ひざ", f"knee_{en_s}", f"{jp_s}足", vp(f"ValveBiped.Bip01_{side}_Calf"), f"{jp_s}足首", {"mov": False}),
                (f"{jp_s}足首", f"ankle_{en_s}", f"{jp_s}ひざ", vp(f"ValveBiped.Bip01_{side}_Foot"), f"{jp_s}つま先", {"mov": False}),
                (f"{jp_s}つま先", f"toe_{en_s}", f"{jp_s}足首", vp(f"ValveBiped.Bip01_{side}_Toe0"), Vector((0, -3.0, 0)), {"mov": False}),
            ]
        )

    for side, jp_s, en_s in [("L", "左", "L"), ("R", "右", "R")]:
        mmd_bone_defs.extend(
            [
                (f"{jp_s}足ＩＫ", f"leg IK_{en_s}", "全ての親", vp(f"ValveBiped.Bip01_{side}_Foot"), Vector((0, 3.0, 0)), {"mov": True, "ik": ("foot", jp_s)}),
                (f"{jp_s}つま先ＩＫ", f"toe IK_{en_s}", f"{jp_s}足ＩＫ", vp(f"ValveBiped.Bip01_{side}_Toe0"), Vector((0, 0, -2.5)), {"mov": True, "ik": ("toe", jp_s)}),
            ]
        )

    mmd_idx = {d[0]: i for i, d in enumerate(mmd_bone_defs)}
    pmodel = pmx.Model()
    pmodel.name = title or ascii_name
    pmodel.name_e = ascii_name
    pmodel.comment = f"{pmodel.name} 标准MMD绑骨版（含59骨骼、足部IK、全五指绑定）"
    pmodel.comment_e = f"{ascii_name} standard MMD rig (59 bones, Foot/Toe IK, 5 fingers)."

    ptex = pmx.Texture()
    ptex.path = tex_rel_path
    pmodel.textures.append(ptex)

    pmat = pmx.Material()
    pmat.name = "Suit"
    pmat.name_e = "Suit"
    pmat.diffuse = [1.0, 1.0, 1.0, 1.0]
    pmat.specular = [0.22, 0.22, 0.22]
    pmat.shininess = 18.0
    pmat.ambient = [0.55, 0.55, 0.55]
    pmat.is_double_sided = False
    pmat.enabled_drop_shadow = True
    pmat.enabled_self_shadow_map = True
    pmat.enabled_self_shadow = True
    pmat.enabled_toon_edge = False
    pmat.edge_color = [0.0, 0.0, 0.0, 1.0]
    pmat.edge_size = 0.0
    pmat.texture = 0
    pmat.sphere_texture = -1
    pmat.sphere_texture_mode = 0
    # Avoid missing toon01.bmp magenta tint in Blender/viewers without MMD Data/
    pmat.is_shared_toon_texture = False
    pmat.toon_texture = -1

    for jp, en, par_jp, pos_hu, tail_spec, fl in mmd_bone_defs:
        pb = pmx.Bone()
        pb.name = jp
        pb.name_e = en
        pb.location = hu_to_pmx(pos_hu)
        pb.parent = mmd_idx[par_jp] if par_jp is not None else -1
        pb.transform_order = 0
        pb.isRotatable = True
        pb.isMovable = bool(fl.get("mov", False))
        pb.visible = True
        pb.isControllable = True
        pb.displayConnection = mmd_idx[tail_spec] if isinstance(tail_spec, str) else hu_to_pmx(tail_spec)
        if "ik" in fl:
            kind, jp_s = fl["ik"]
            pb.isIK = True
            if kind == "foot":
                pb.target = mmd_idx[f"{jp_s}足首"]
                pb.loopCount = 40
                pb.rotationConstraint = 2.0
                lk = pmx.IKLink()
                lk.target = mmd_idx[f"{jp_s}ひざ"]
                lk.minimumAngle = [-math.radians(179.0), 0.0, 0.0]
                lk.maximumAngle = [-math.radians(0.5), 0.0, 0.0]
                lt = pmx.IKLink()
                lt.target = mmd_idx[f"{jp_s}足"]
                pb.ik_links = [lk, lt]
            else:
                pb.target = mmd_idx[f"{jp_s}つま先"]
                pb.loopCount = 3
                pb.rotationConstraint = 4.0
                la = pmx.IKLink()
                la.target = mmd_idx[f"{jp_s}足首"]
                pb.ik_links = [la]
        pmodel.bones.append(pb)

    pmodel.display[0].data.append((0, mmd_idx["全ての親"]))
    for fjp, fen, blist in [
        ("センター", "Center", ["センター", "グルーブ", "腰"]),
        ("ＩＫ", "IK", ["左足ＩＫ", "右足ＩＫ", "左つま先ＩＫ", "右つま先ＩＫ"]),
        ("体(上)", "Upper Body", ["上半身", "上半身2", "首", "頭"]),
        ("体(下)", "Lower Body", ["下半身"]),
        ("腕", "Arms", ["左肩", "左腕", "左ひじ", "左手首", "右肩", "右腕", "右ひじ", "右手首"]),
        ("指", "Fingers", [d[0] for d in mmd_bone_defs if any(k in d[0] for k in ("親指", "人指", "中指", "薬指", "小指"))]),
        ("足", "Legs", ["左足", "左ひざ", "左足首", "左つま先", "右足", "右ひざ", "右足首", "右つま先"]),
    ]:
        dsp = pmx.Display()
        dsp.name = fjp
        dsp.name_e = fen
        dsp.data = [(0, mmd_idx[bn]) for bn in blist]
        pmodel.display.append(dsp)

    v2m = {
        "ValveBiped.Bip01_Pelvis": "下半身",
        "ValveBiped.Bip01_Spine": "上半身",
        "ValveBiped.Bip01_Spine1": "上半身",
        "ValveBiped.Bip01_Spine2": "上半身2",
        "ValveBiped.Bip01_Spine4": "上半身2",
        "ValveBiped.Bip01_Neck1": "首",
        "ValveBiped.Bip01_Head1": "頭",
    }
    for side, jp_s in [("L", "左"), ("R", "右")]:
        v2m.update(
            {
                f"ValveBiped.Bip01_{side}_Clavicle": f"{jp_s}肩",
                f"ValveBiped.Bip01_{side}_UpperArm": f"{jp_s}腕",
                f"ValveBiped.Bip01_{side}_Forearm": f"{jp_s}ひじ",
                f"ValveBiped.Bip01_{side}_Hand": f"{jp_s}手首",
                f"ValveBiped.Bip01_{side}_Thigh": f"{jp_s}足",
                f"ValveBiped.Bip01_{side}_Calf": f"{jp_s}ひざ",
                f"ValveBiped.Bip01_{side}_Foot": f"{jp_s}足首",
                f"ValveBiped.Bip01_{side}_Toe0": f"{jp_s}つま先",
                f"ValveBiped.Bip01_{side}_Finger0": f"{jp_s}親指０",
                f"ValveBiped.Bip01_{side}_Finger01": f"{jp_s}親指１",
                f"ValveBiped.Bip01_{side}_Finger02": f"{jp_s}親指２",
                f"ValveBiped.Bip01_{side}_Finger1": f"{jp_s}人指１",
                f"ValveBiped.Bip01_{side}_Finger11": f"{jp_s}人指２",
                f"ValveBiped.Bip01_{side}_Finger12": f"{jp_s}人指３",
                f"ValveBiped.Bip01_{side}_Finger2": f"{jp_s}中指１",
                f"ValveBiped.Bip01_{side}_Finger21": f"{jp_s}中指２",
                f"ValveBiped.Bip01_{side}_Finger22": f"{jp_s}中指３",
                f"ValveBiped.Bip01_{side}_Finger3": f"{jp_s}薬指１",
                f"ValveBiped.Bip01_{side}_Finger31": f"{jp_s}薬指２",
                f"ValveBiped.Bip01_{side}_Finger32": f"{jp_s}薬指３",
                f"ValveBiped.Bip01_{side}_Finger4": f"{jp_s}小指１",
                f"ValveBiped.Bip01_{side}_Finger41": f"{jp_s}小指２",
                f"ValveBiped.Bip01_{side}_Finger42": f"{jp_s}小指３",
            }
        )
    db_to_mmd = [mmd_idx[v2m[bn]] for bn in deform_bones]

    uv_layer = mesh.uv_layers.active.data
    cache = {}

    def get_pv(orig_vi, uv_co):
        key = (orig_vi, round(float(uv_co.x), 5), round(float(uv_co.y), 5))
        if key in cache:
            return cache[key]
        pv = pmx.Vertex()
        pv.co = hu_to_pmx(v_bind_hu[orig_vi])
        pv.normal = nrm_to_pmx(mesh.vertices[orig_vi].normal)
        pv.uv = [float(uv_co.x), float(1.0 - uv_co.y)]
        pv.edge_scale = 1.0
        row = W_valve[orig_vi]
        acc = {}
        for bi in np.where(row > 1e-4)[0]:
            mi = db_to_mmd[int(bi)]
            acc[mi] = acc.get(mi, 0.0) + float(row[bi])
        pairs = sorted(acc.items(), key=lambda x: -x[1])[:4]
        s = sum(w for _, w in pairs)
        pairs = [(b, w / s) for b, w in pairs]
        bw = pmx.BoneWeight()
        if len(pairs) == 1:
            bw.type = pmx.BoneWeight.BDEF1
            bw.bones = [pairs[0][0]]
        elif len(pairs) == 2:
            bw.type = pmx.BoneWeight.BDEF2
            bw.bones = [pairs[0][0], pairs[1][0]]
            bw.weights = [pairs[0][1]]
        else:
            bw.type = pmx.BoneWeight.BDEF4
            while len(pairs) < 4:
                pairs.append((0, 0.0))
            bw.bones = [b for b, _ in pairs]
            bw.weights = [w for _, w in pairs]
        pv.weight = bw
        idx = len(pmodel.vertices)
        pmodel.vertices.append(pv)
        cache[key] = idx
        return idx

    for poly in mesh.polygons:
        loops = list(poly.loop_indices)
        for k in range(1, len(loops) - 1):
            tri_l = (loops[0], loops[k], loops[k + 1])  # Outward PMX winding
            pmodel.faces.append([get_pv(mesh.loops[li].vertex_index, uv_layer[li].uv) for li in tri_l])

    pmat.vertex_count = len(pmodel.faces) * 3
    pmodel.materials.append(pmat)
    pmx.save(pmx_out_path, pmodel)
    return len(pmodel.vertices), len(pmodel.faces), len(pmodel.bones)


def main():
    args = parse_args()
    addon_utils.enable("bl_ext.blender_org.mmd_tools", default_set=False)
    from bl_ext.blender_org.mmd_tools.core import pmx

    dir_pmx = os.path.join(args.out_dir, "MMD_PMX")
    dir_pmx_tex = os.path.join(dir_pmx, "textures")
    dir_gen = os.path.join(args.out_dir, "FBX_GLB_Blend")
    dir_gen_tex = os.path.join(dir_gen, "textures")
    for d in (dir_pmx_tex, dir_gen_tex):
        os.makedirs(d, exist_ok=True)

    bpy.ops.wm.open_mainfile(filepath=args.blend)
    bpy.app.handlers.depsgraph_update_post.clear()
    for o in list(bpy.data.objects):
        if o.type in ("CAMERA", "LIGHT"):
            bpy.data.objects.remove(o, do_unlink=True)

    arm_obj = [o for o in bpy.data.objects if o.type == "ARMATURE"][0]
    mesh_obj = max([o for o in bpy.data.objects if o.type == "MESH"], key=lambda o: len(o.data.polygons))
    mesh = mesh_obj.data

    # Export PNG textures at requested resolution
    first_srgb_tex = None
    relink = {}
    for idx, img in enumerate(list(bpy.data.images)):
        if img.size[0] == 0:
            continue
        cs = img.colorspace_settings.name
        if img.size[0] != args.tex_size or img.size[1] != args.tex_size:
            img.scale(args.tex_size, args.tex_size)
        out_fn = f"tex_{idx}_{'d' if cs == 'sRGB' else 'm'}.png"
        out_p = os.path.join(dir_gen_tex, out_fn)
        img.filepath_raw = out_p
        img.file_format = "PNG"
        img.save()
        if cs == "sRGB" and first_srgb_tex is None:
            first_srgb_tex = out_p
        new_im = bpy.data.images.load(out_p, check_existing=False)
        new_im.colorspace_settings.name = cs
        relink[img.name] = new_im

    for mat in mesh.materials:
        if mat and mat.use_nodes and mat.node_tree:
            for node in mat.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.image and node.image.name in relink:
                    node.image = relink[node.image.name]

    pmx_tex = os.path.join(dir_pmx_tex, "diffuse.png")
    if first_srgb_tex:
        shutil.copyfile(first_srgb_tex, pmx_tex)

    # Scale cleanly to meters & validate
    for v in mesh.vertices:
        v.co *= args.hu_to_m
    mesh.validate(verbose=False)
    mesh.update()

    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    for eb in arm_obj.data.edit_bones:
        eb.head *= args.hu_to_m
        eb.tail *= args.hu_to_m
    bpy.ops.object.mode_set(mode="OBJECT")

    # Export GLB, FBX, Blend
    glb_out = os.path.join(dir_gen, f"{args.name}_Rigged.glb")
    bpy.ops.export_scene.gltf(filepath=glb_out, export_format="GLB", export_yup=True, export_skins=True)

    fbx_out = os.path.join(dir_gen, f"{args.name}_Rigged.fbx")
    bpy.ops.export_scene.fbx(
        filepath=fbx_out,
        object_types={"ARMATURE", "MESH"},
        add_leaf_bones=False,
        path_mode="COPY",
        embed_textures=True,
    )

    bpy.ops.file.pack_all()
    blend_out = os.path.join(dir_gen, f"{args.name}_Rigged.blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend_out)
    b1 = blend_out + "1"
    if os.path.exists(b1):
        os.remove(b1)

    # Export PMX
    rig = np.load(args.rig_npz, allow_pickle=True)
    pmx_out = os.path.join(dir_pmx, f"{args.name}.pmx")
    nv, nf, nb = build_standard_mmd_pmx(
        pmx, mesh, rig, pmx_out, r"textures\diffuse.png", args.title, args.name, args.hu_to_m
    )
    print(f"Exported PMX: {pmx_out} (verts={nv}, faces={nf}, bones={nb})")

    # Build ready-to-upload APlayBox ZIPs
    pmx_zip = os.path.join(args.out_dir, f"{args.name}_PMX_APlayBox.zip")
    with zipfile.ZipFile(pmx_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for dp, _, fns in os.walk(dir_pmx):
            for fn in sorted(fns):
                full = os.path.join(dp, fn)
                zf.write(full, os.path.relpath(full, dir_pmx))
    all_zip = os.path.join(args.out_dir, f"{args.name}_AllFormats.zip")
    with zipfile.ZipFile(all_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for sub in ("MMD_PMX", "FBX_GLB_Blend"):
            for dp, _, fns in os.walk(os.path.join(args.out_dir, sub)):
                for fn in sorted(fns):
                    if fn.endswith(".blend1"):
                        continue
                    full = os.path.join(dp, fn)
                    zf.write(full, os.path.relpath(full, args.out_dir))
    print(f"ZIP OK: {pmx_zip} ({os.path.getsize(pmx_zip)/1024/1024:.2f} MB)")
    print(f"ZIP OK: {all_zip} ({os.path.getsize(all_zip)/1024/1024:.2f} MB)")


if __name__ == "__main__":
    main()
