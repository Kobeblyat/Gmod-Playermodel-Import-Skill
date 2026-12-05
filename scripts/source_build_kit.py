#!/usr/bin/env python3
"""Zero-Hallucination Source Engine Build Kit for Garry's Mod Playermodels & NPCs (v2.1).

Reusable Blender/Python library that eliminates every error-prone low-level Source Engine
step for Path A (unrigged / scratch-rigged characters) and custom rigs:
  - Auto-extracts official m_anm, f_anm & c_arms_citizen skeletons from garrysmod_dir.vpk
  - Connected-components 5-finger tip detector (no 50-turn manual slicing loops!)
  - Zero-Rotation-Delta Proportion Trick builder + vectorized LBS baking + Z=0.000 ground snap
  - Strictly formatted Valve SMD exporters (ALWAYS includes <num_links>, prevents StudioMDL crashes)
  - 15-solid mathematically convex ragdoll physics SMD builder (exact 1 convex element per solid)
  - 17 tight local-space $hbox hitboxes QCI generator
  - Fitted 43-bone c_arms_citizen First-Person C-Arms SMD builder
  - 4-MDL QC generator (with Valve's exact 14 $jointconstrain + 13 $jointcollide + 10 attachments + 4 IK chains)
  - Shared-realm lua/autorun/<id>_playermodel.lua & addon.json writer (never wraps in `if SERVER then return end`)

Import from your Blender rigging script:
  sys.path.insert(0, "<skill>/scripts")
  import source_build_kit as sbk
"""

import json
import math
import os
import shutil
import subprocess
import sys

import numpy as np

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from vpk_mdl_utils import extract_vpk_file, load_mdl_bones, read_vpk_dir


# ---------------------------------------------------------------------------
# 1. Official Valve Skeleton Extraction & FK
# ---------------------------------------------------------------------------
def load_or_extract_valve_refs(game_dir, cache_path=None):
    """Load cached valve_refs.json or extract m_anm, f_anm & c_arms_citizen directly from garrysmod_dir.vpk."""
    if cache_path and os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            return json.load(f)
    vpk_path = os.path.join(game_dir, "garrysmod_dir.vpk")
    if not os.path.exists(vpk_path):
        raise FileNotFoundError(f"Missing {vpk_path}")
    entries = read_vpk_dir(vpk_path)
    refs = {}
    for key, rel in (
        ("m_anm", "models/m_anm.mdl"),
        ("f_anm", "models/f_anm.mdl"),
        ("c_arms_citizen", "models/weapons/c_arms_citizen.mdl"),
    ):
        if rel not in entries:
            raise RuntimeError(f"Missing {rel} in {vpk_path}")
        raw = extract_vpk_file(vpk_path, entries[rel])
        refs[key] = {"bones": load_mdl_bones(raw)}
    if cache_path:
        os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(refs, f)
    return refs


def valve_world_pose(bone_list):
    """Compute world-space {name: (Vector pos, Matrix3 rot)} for a Valve MDL bone array."""
    from mathutils import Euler, Vector

    world = {}
    for b in bone_list:
        pos = Vector(b["pos"])
        rot = Euler(b["rot_xyz"], "XYZ").to_matrix()
        p = b["parent"]
        if p == -1:
            world[b["idx"]] = (pos, rot)
        else:
            pp, pr = world[p]
            world[b["idx"]] = (pp + pr @ pos, pr @ rot)
    return {b["name"]: world[b["idx"]] for b in bone_list}


# ---------------------------------------------------------------------------
# 2. Fast Connected-Components 5-Finger Detector (prevents manual slicing loops)
# ---------------------------------------------------------------------------
def find_5_finger_tips_from_hand_mesh(verts_np, edges_list, wrist_pos, hand_dir, side="L"):
    """Detect all 5 finger (base, tip) points in <1s using mesh-graph connected components.

    Args:
        verts_np: (N, 3) float64 vertex coordinates in HU (facing -Y, up +Z, left +X).
        edges_list: list of (v0, v1) mesh edges.
        wrist_pos: (3,) wrist joint position in HU.
        hand_dir: (3,) unit vector from elbow/wrist outward toward middle fingertip.
        side: "L" (X > 0) or "R" (X < 0).

    Returns:
        dict {0..4: (base_vec3, tip_vec3)} ordered Thumb(0), Index(1), Middle(2), Ring(3), Pinky(4),
        or partial dict with sensible anatomical fallbacks if any finger is fused.
    """
    wrist = np.asarray(wrist_pos, dtype=np.float64)
    hdir = np.asarray(hand_dir, dtype=np.float64)
    hdir = hdir / max(np.linalg.norm(hdir), 1e-8)
    sgn = 1.0 if side == "L" else -1.0

    adj = [[] for _ in range(len(verts_np))]
    for a, b in edges_list:
        adj[a].append(b)
        adj[b].append(a)

    rel = verts_np - wrist[None, :]
    d_along = rel @ hdir
    radial = np.linalg.norm(rel - d_along[:, None] * hdir[None, :], axis=1)
    hand_mask = (verts_np[:, 0] * sgn > abs(wrist[0]) - 2.0) & (d_along > 0.5) & (d_along < 9.5) & (radial < 4.5)

    def connected_comps(mask):
        idx = np.where(mask)[0]
        s = set(idx.tolist())
        vis = set()
        comps = []
        for v in idx:
            vi = int(v)
            if vi in vis:
                continue
            q = [vi]
            vis.add(vi)
            c = []
            while q:
                cur = q.pop()
                c.append(cur)
                for nb in adj[cur]:
                    if nb in s and nb not in vis:
                        vis.add(nb)
                        q.append(nb)
            if len(c) >= 4:
                comps.append(c)
        return comps

    # Sweep slice threshold along hand_dir to find where 4 main fingers cleanly separate
    best_4 = []
    for frac in (0.40, 0.48, 0.54, 0.60, 0.66):
        max_d = float(d_along[hand_mask].max()) if np.any(hand_mask) else 5.0
        comps = connected_comps(hand_mask & (d_along > max_d * frac))
        if len(comps) >= 4:
            # Sort by Y ascending (front -Y = index -> back +Y = pinky)
            comps.sort(key=lambda c: float(verts_np[c, 1].mean()))
            best_4 = comps[:4]
            break

    # Detect thumb in front (-Y) nearer to wrist
    thumb_pts = verts_np[hand_mask & (verts_np[:, 1] < wrist[1] - 0.8)]
    result = {}
    if len(thumb_pts) >= 4:
        t_tip = thumb_pts[np.argmax((thumb_pts - wrist) @ hdir)]
        t_base = wrist + (t_tip - wrist) * 0.35 + np.array([0.0, -0.3, -0.1])
        result[0] = (t_base, t_tip)
    else:
        result[0] = (wrist + hdir * 1.1 + np.array([0.0, -1.0, -0.4]), wrist + hdir * 2.8 + np.array([0.0, -1.6, -0.8]))

    if len(best_4) == 4:
        for fi, c in enumerate(best_4, start=1):
            p = verts_np[c]
            proj = (p - wrist) @ hdir
            tip = p[np.argmax(proj)]
            base = p[np.argmin(proj)]
            result[fi] = (base, tip)
    else:
        # Clean proportional fallback relative to wrist & hand_dir
        y_offs = {1: -1.1, 2: -0.25, 3: 0.65, 4: 1.50}
        lens = {1: 2.3, 2: 2.5, 3: 2.3, 4: 1.8}
        for fi in (1, 2, 3, 4):
            base = wrist + hdir * 2.7 + np.array([0.0, y_offs[fi], 0.0])
            tip = base + hdir * lens[fi]
            result[fi] = (base, tip)
    return result


# ---------------------------------------------------------------------------
# 3. Zero-Rotation-Delta Proportion Trick & Vectorized LBS Bake
# ---------------------------------------------------------------------------
def get_primary_child_map():
    m = {
        "ValveBiped.Bip01_Spine": "ValveBiped.Bip01_Spine1",
        "ValveBiped.Bip01_Spine1": "ValveBiped.Bip01_Spine2",
        "ValveBiped.Bip01_Spine2": "ValveBiped.Bip01_Spine4",
        "ValveBiped.Bip01_Spine4": "ValveBiped.Bip01_Neck1",
        "ValveBiped.Bip01_Neck1": "ValveBiped.Bip01_Head1",
    }
    for s in ("L", "R"):
        m[f"ValveBiped.Bip01_{s}_Clavicle"] = f"ValveBiped.Bip01_{s}_UpperArm"
        m[f"ValveBiped.Bip01_{s}_UpperArm"] = f"ValveBiped.Bip01_{s}_Forearm"
        m[f"ValveBiped.Bip01_{s}_Forearm"] = f"ValveBiped.Bip01_{s}_Hand"
        m[f"ValveBiped.Bip01_{s}_Hand"] = f"ValveBiped.Bip01_{s}_Finger2"
        m[f"ValveBiped.Bip01_{s}_Thigh"] = f"ValveBiped.Bip01_{s}_Calf"
        m[f"ValveBiped.Bip01_{s}_Calf"] = f"ValveBiped.Bip01_{s}_Foot"
        m[f"ValveBiped.Bip01_{s}_Foot"] = f"ValveBiped.Bip01_{s}_Toe0"
        for fi in range(5):
            m[f"ValveBiped.Bip01_{s}_Finger{fi}"] = f"ValveBiped.Bip01_{s}_Finger{fi}1"
            m[f"ValveBiped.Bip01_{s}_Finger{fi}1"] = f"ValveBiped.Bip01_{s}_Finger{fi}2"
    return m


def build_zero_delta_rig(ref_bones, pts, tips):
    """Build M_mesh (m_pos, m_rot) and Zero-Rotation-Delta M_valve_custom (t_custom, rot_std, vc_world)."""
    from mathutils import Euler, Quaternion, Vector

    v_world = valve_world_pose(ref_bones)
    primary_child = get_primary_child_map()

    m_pos = {k: Vector(v) for k, v in pts.items()}
    tips_v = {k: Vector(v) for k, v in tips.items()}
    m_rot = {}

    for b in ref_bones:
        nm = b["name"]
        v_r = v_world[nm][1]
        if nm in ("ValveBiped.Bip01_Pelvis", "ValveBiped.Bip01_Head1", "ValveBiped.forward"):
            m_rot[nm] = v_r.copy()
        elif nm in primary_child and nm in m_pos and primary_child[nm] in m_pos:
            mdir = (m_pos[primary_child[nm]] - m_pos[nm]).normalized()
            vx = (v_r @ Vector((1, 0, 0))).normalized()
            mr = vx.rotation_difference(mdir).to_matrix() @ v_r
            # Align Hand palm roll to match Valve weapon-grip plane
            if nm.endswith("_Hand"):
                side = "L" if "_L_" in nm else "R"
                f1 = f"ValveBiped.Bip01_{side}_Finger1"
                f4 = f"ValveBiped.Bip01_{side}_Finger4"
                if f1 in m_pos and f4 in m_pos:
                    want_z = m_pos[f1] - m_pos[f4]
                    if side == "R":
                        want_z = -want_z
                    want_z = (want_z - mdir * want_z.dot(mdir)).normalized()
                    cur_z = (mr @ Vector((0, 0, 1))).normalized()
                    sin_a = cur_z.cross(want_z).dot(mdir)
                    cos_a = max(-1.0, min(1.0, cur_z.dot(want_z)))
                    mr = Quaternion(mdir, math.atan2(sin_a, cos_a)).to_matrix() @ mr
            m_rot[nm] = mr
        elif nm in tips_v and nm in m_pos:
            mdir = (tips_v[nm] - m_pos[nm]).normalized()
            vx = (v_r @ Vector((1, 0, 0))).normalized()
            m_rot[nm] = vx.rotation_difference(mdir).to_matrix() @ v_r
        else:
            m_rot[nm] = v_r.copy()

    for side in ("L", "R"):
        hnm = f"ValveBiped.Bip01_{side}_Hand"
        anm = f"ValveBiped.Anim_Attachment_{side}H"
        f2nm = f"ValveBiped.Bip01_{side}_Finger2"
        ab = next(b for b in ref_bones if b["name"] == anm)
        hand_scale = (m_pos[f2nm] - m_pos[hnm]).length / max((v_world[f2nm][0] - v_world[hnm][0]).length, 1e-4)
        m_pos[anm] = m_pos[hnm] + m_rot[hnm] @ (Vector(ab["pos"]) * hand_scale)
        m_rot[anm] = m_rot[hnm] @ Euler(ab["rot_xyz"], "XYZ").to_matrix()

    axial_children = set(primary_child.values())
    for side in ("L", "R"):
        axial_children.discard(f"ValveBiped.Bip01_{side}_Finger2")

    t_custom = {}
    rot_std = {}
    vc_world = {}
    for b in ref_bones:
        nm = b["name"]
        pidx = b["parent"]
        rot_std[nm] = tuple(b["rot_xyz"])
        loc_rot = Euler(b["rot_xyz"], "XYZ").to_matrix()
        t_s = Vector(b["pos"])
        if pidx == -1:
            tc = m_pos[nm].copy()
            t_custom[nm] = tc
            vc_world[nm] = (tc.copy(), loc_rot.copy())
        else:
            pnm = ref_bones[pidx]["name"]
            pp, pr = vc_world[pnm]
            if nm == "ValveBiped.forward":
                tc = Vector((0.0, 0.0, 0.0))
            elif "Anim_Attachment_" in nm:
                side = "L" if "LH" in nm else "R"
                hnm = f"ValveBiped.Bip01_{side}_Hand"
                f2nm = f"ValveBiped.Bip01_{side}_Finger2"
                hand_scale = (m_pos[f2nm] - m_pos[hnm]).length / max((v_world[f2nm][0] - v_world[hnm][0]).length, 1e-4)
                tc = t_s * hand_scale
            elif nm in axial_children and t_s.length > 1e-4:
                tc = t_s.normalized() * (m_pos[nm] - m_pos[pnm]).length
            else:
                tc = m_rot[pnm].transposed() @ (m_pos[nm] - m_pos[pnm])
            t_custom[nm] = tc
            vc_world[nm] = (pp + pr @ tc, pr @ loc_rot)

    # Initial Pelvis.z calibration from L_Foot height
    foot_dz = m_pos["ValveBiped.Bip01_L_Foot"].z - vc_world["ValveBiped.Bip01_L_Foot"][0].z
    t_custom["ValveBiped.Bip01_Pelvis"].z += foot_dz
    vc_world = {}
    for b in ref_bones:
        nm = b["name"]
        pidx = b["parent"]
        loc_rot = Euler(rot_std[nm], "XYZ").to_matrix()
        tc = t_custom[nm]
        if pidx == -1:
            vc_world[nm] = (tc.copy(), loc_rot.copy())
        else:
            pp, pr = vc_world[ref_bones[pidx]["name"]]
            vc_world[nm] = (pp + pr @ tc, pr @ loc_rot)

    return m_pos, m_rot, t_custom, rot_std, vc_world


def bake_lbs_mesh(verts_orig, normals_orig, ref_bones, m_pos, m_rot, t_custom, vc_world, b_indices, b_weights, ground_snap=True):
    """Deform vertices & normals via LBS from M_mesh -> M_valve_custom and optionally snap feet to Z = 0.000."""
    from mathutils import Matrix, Vector

    n_bones = len(ref_bones)
    M_rel = np.zeros((n_bones, 4, 4), dtype=np.float64)
    R_rel = np.zeros((n_bones, 3, 3), dtype=np.float64)
    for b in ref_bones:
        nm = b["name"]
        i = b["idx"]
        Mm = Matrix.Translation(m_pos[nm]) @ m_rot[nm].to_4x4()
        vc_p, vc_r = vc_world[nm]
        Mv = Matrix.Translation(vc_p) @ vc_r.to_4x4()
        delta = Mv @ Mm.inverted()
        M_rel[i] = np.array(delta, dtype=np.float64)
        R_rel[i] = np.array(delta.to_3x3(), dtype=np.float64)

    n = len(verts_orig)
    vh = np.hstack([verts_orig, np.ones((n, 1))])
    out_v = np.zeros((n, 3), dtype=np.float64)
    out_n = np.zeros((n, 3), dtype=np.float64)
    for k in range(3):
        bi = b_indices[:, k]
        bw = b_weights[:, k][:, None]
        out_v += bw * np.einsum("nij,nj->ni", M_rel[bi], vh)[:, :3]
        out_n += bw * np.einsum("nij,nj->ni", R_rel[bi], normals_orig)
    out_n /= np.maximum(np.linalg.norm(out_n, axis=1, keepdims=True), 1e-8)

    if ground_snap:
        min_z = float(out_v[:, 2].min())
        if abs(min_z) > 1e-6:
            out_v[:, 2] -= min_z
            t_custom["ValveBiped.Bip01_Pelvis"].z -= min_z
            for nm in list(vc_world.keys()):
                p, r = vc_world[nm]
                vc_world[nm] = (Vector((p.x, p.y, p.z - min_z)), r)
    return out_v, out_n


# ---------------------------------------------------------------------------
# 4. Strict Valve SMD Exporters (ALWAYS includes <num_links>!)
# ---------------------------------------------------------------------------
def write_anim_smd(path, bones, t_arr, rot_arr):
    """Write a 1-frame Valve animation SMD (reference / proportions)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    lines = ["version 1", "nodes"]
    for b in bones:
        lines.append(f'{b["idx"]} "{b["name"]}" {b["parent"]}')
    lines.extend(["end", "skeleton", "time 0"])
    for i in range(len(bones)):
        px, py, pz = t_arr[i]
        rx, ry, rz = rot_arr[i]
        lines.append(f"{i} {px:.6f} {py:.6f} {pz:.6f} {rx:.6f} {ry:.6f} {rz:.6f}")
    lines.append("end\n")
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(lines))


def write_mesh_smd(path, bones, t_arr, rot_arr, verts, normals, tri_vidx, tri_uvs, b_idx, b_w, tri_mats):
    """Write a strict Valve reference mesh SMD.

    Vertex format (CRITICAL — never omit <num_links>!):
      <parent_bone> <x> <y> <z> <nx> <ny> <nz> <u> <v> <num_links> <b0> <w0> [<b1> <w1> ...]
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    lines = ["version 1", "nodes"]
    for b in bones:
        lines.append(f'{b["idx"]} "{b["name"]}" {b["parent"]}')
    lines.extend(["end", "skeleton", "time 0"])
    for i in range(len(bones)):
        px, py, pz = t_arr[i]
        rx, ry, rz = rot_arr[i]
        lines.append(f"{i} {px:.6f} {py:.6f} {pz:.6f} {rx:.6f} {ry:.6f} {rz:.6f}")
    lines.extend(["end", "triangles"])

    is_single_mat = isinstance(tri_mats, str)
    for ti in range(len(tri_vidx)):
        lines.append(tri_mats if is_single_mat else tri_mats[ti])
        for ci in range(3):
            vi = int(tri_vidx[ti, ci])
            vx, vy, vz = verts[vi]
            nx, ny, nz = normals[vi]
            u, v = tri_uvs[ti, ci]
            links = [(int(b_idx[vi, k]), float(b_w[vi, k])) for k in range(3) if float(b_w[vi, k]) > 1e-5]
            wsum = sum(w for _, w in links)
            if wsum <= 1e-6:
                links = [(0, 1.0)]
                wsum = 1.0
            p_bone = links[0][0]
            lstr = f"{len(links)} " + " ".join(f"{bi} {w / wsum:.6f}" for bi, w in links)
            lines.append(f"{p_bone} {vx:.6f} {vy:.6f} {vz:.6f} {nx:.6f} {ny:.6f} {nz:.6f} {u:.6f} {v:.6f} {lstr}")
    lines.append("end\n")
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------------------
# 5. 15-Solid Mathematically Convex Ragdoll Physics SMD (Zero 0-Byte Failures!)
# ---------------------------------------------------------------------------
SOLID_BONES_15 = [
    "ValveBiped.Bip01_Pelvis",
    "ValveBiped.Bip01_Spine2",
    "ValveBiped.Bip01_Head1",
    "ValveBiped.Bip01_L_UpperArm",
    "ValveBiped.Bip01_L_Forearm",
    "ValveBiped.Bip01_L_Hand",
    "ValveBiped.Bip01_R_UpperArm",
    "ValveBiped.Bip01_R_Forearm",
    "ValveBiped.Bip01_R_Hand",
    "ValveBiped.Bip01_L_Thigh",
    "ValveBiped.Bip01_L_Calf",
    "ValveBiped.Bip01_L_Foot",
    "ValveBiped.Bip01_R_Thigh",
    "ValveBiped.Bip01_R_Calf",
    "ValveBiped.Bip01_R_Foot",
]


def _map_bone_to_solid_15(bn):
    if bn in ("ValveBiped.Bip01_Pelvis", "ValveBiped.Bip01_Spine"):
        return "ValveBiped.Bip01_Pelvis"
    if bn in (
        "ValveBiped.Bip01_Spine1",
        "ValveBiped.Bip01_Spine2",
        "ValveBiped.Bip01_Spine4",
        "ValveBiped.Bip01_L_Clavicle",
        "ValveBiped.Bip01_R_Clavicle",
    ):
        return "ValveBiped.Bip01_Spine2"
    if bn in ("ValveBiped.Bip01_Neck1", "ValveBiped.Bip01_Head1", "ValveBiped.forward"):
        return "ValveBiped.Bip01_Head1"
    for side in ("L", "R"):
        if f"_{side}_Finger" in bn or bn == f"ValveBiped.Bip01_{side}_Hand" or f"Attachment_{side}H" in bn:
            return f"ValveBiped.Bip01_{side}_Hand"
        if bn in (f"ValveBiped.Bip01_{side}_Toe0", f"ValveBiped.Bip01_{side}_Foot"):
            return f"ValveBiped.Bip01_{side}_Foot"
        for part in ("UpperArm", "Forearm", "Thigh", "Calf"):
            if bn == f"ValveBiped.Bip01_{side}_{part}":
                return bn
    return "ValveBiped.Bip01_Pelvis"


def build_15_solid_physics_smd(path, bones, t_arr, rot_arr, verts, b_idx):
    """Build 15 shrunk (86-88%) convex hulls, simplify to ~34 tris each, re-convexify & export valid SMD.

    Guarantees StudioMDL outputs exact `1 convex elements` per solid and a working `.phy` ragdoll.
    """
    import bmesh
    import bpy
    from mathutils import Vector

    bname_to_idx = {b["name"]: b["idx"] for b in bones}
    idx_to_bname = {b["idx"]: b["name"] for b in bones}

    solid_verts = {sb: [] for sb in SOLID_BONES_15}
    for vi in range(len(verts)):
        sb = _map_bone_to_solid_15(idx_to_bname[int(b_idx[vi, 0])])
        solid_verts[sb].append(verts[vi])

    lines = ["version 1", "nodes"]
    for b in bones:
        lines.append(f'{b["idx"]} "{b["name"]}" {b["parent"]}')
    lines.extend(["end", "skeleton", "time 0"])
    for i in range(len(bones)):
        px, py, pz = t_arr[i]
        rx, ry, rz = rot_arr[i]
        lines.append(f"{i} {px:.6f} {py:.6f} {pz:.6f} {rx:.6f} {ry:.6f} {rz:.6f}")
    lines.extend(["end", "triangles"])

    for sb in SOLID_BONES_15:
        pts = np.asarray(solid_verts[sb], dtype=np.float64)
        if len(pts) < 8:
            raise RuntimeError(f"Ragdoll solid {sb} has only {len(pts)} vertices — check rigging weights!")
        # Trim outer 2% skirt/hair outliers for clean ragdoll joint clearance
        lo = np.percentile(pts, 2.0, axis=0)
        hi = np.percentile(pts, 98.0, axis=0)
        mask = np.all((pts >= lo) & (pts <= hi), axis=1)
        if mask.sum() >= 12:
            pts = pts[mask]
        ctr = pts.mean(axis=0)
        sf = 0.85 if sb in ("ValveBiped.Bip01_Pelvis", "ValveBiped.Bip01_Spine2", "ValveBiped.Bip01_Head1") else 0.88
        pts_shrunk = ctr + (pts - ctr) * sf

        bm = bmesh.new()
        for p in pts_shrunk:
            bm.verts.new(Vector(p))
        bmesh.ops.convex_hull(bm, input=bm.verts[:])
        used = {v for f in bm.faces for v in f.verts}
        del_v = [v for v in bm.verts if v not in used]
        if del_v:
            bmesh.ops.delete(bm, geom=del_v, context="VERTS")
        bmesh.ops.triangulate(bm, faces=bm.faces[:])

        me_tmp = bpy.data.meshes.new(f"_tmp_hull_{sb}")
        bm.to_mesh(me_tmp)
        bm.free()
        ob_tmp = bpy.data.objects.new(f"_tmp_hull_{sb}", me_tmp)
        bpy.context.scene.collection.objects.link(ob_tmp)
        if len(me_tmp.polygons) > 36:
            bpy.context.view_layer.objects.active = ob_tmp
            mod = ob_tmp.modifiers.new("Dec", "DECIMATE")
            mod.decimate_type = "COLLAPSE"
            mod.ratio = 34.0 / len(me_tmp.polygons)
            mod.use_collapse_triangulate = True
            bpy.ops.object.modifier_apply(modifier=mod.name)

        # Re-convexify to guarantee 100% mathematical convexity (`1 convex elements` in StudioMDL)
        bm2 = bmesh.new()
        bm2.from_mesh(ob_tmp.data)
        bmesh.ops.convex_hull(bm2, input=bm2.verts[:])
        used2 = {v for f in bm2.faces for v in f.verts}
        del_v2 = [v for v in bm2.verts if v not in used2]
        if del_v2:
            bmesh.ops.delete(bm2, geom=del_v2, context="VERTS")
        bmesh.ops.triangulate(bm2, faces=bm2.faces[:])
        bmesh.ops.recalc_face_normals(bm2, faces=bm2.faces)
        bm2.normal_update()

        bidx = bname_to_idx[sb]
        for face in bm2.faces:
            lines.append("phys")
            fn = face.normal
            for v in face.verts:
                co = v.co
                lines.append(
                    f"{bidx} {co.x:.6f} {co.y:.6f} {co.z:.6f} {fn.x:.6f} {fn.y:.6f} {fn.z:.6f} 0.0 0.0 1 {bidx} 1.000000"
                )
        bm2.free()
        bpy.data.objects.remove(ob_tmp, do_unlink=True)
        bpy.data.meshes.remove(me_tmp, do_unlink=True)

    lines.append("end\n")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------------------
# 6. 17 Tight Custom Hitboxes QCI
# ---------------------------------------------------------------------------
def write_hitboxes_qci(path, bones, world_pos, world_rot, verts, b_idx, b_w):
    """Write 17 tight local-space $hbox definitions (1.5-98.5th percentile) for hitgroups 1-7."""
    hbox_spec = [
        (1, "ValveBiped.Bip01_Head1"),
        (2, "ValveBiped.Bip01_Spine2"),
        (2, "ValveBiped.Bip01_Spine4"),
        (3, "ValveBiped.Bip01_Pelvis"),
        (3, "ValveBiped.Bip01_Spine1"),
        (4, "ValveBiped.Bip01_L_UpperArm"),
        (4, "ValveBiped.Bip01_L_Forearm"),
        (4, "ValveBiped.Bip01_L_Hand"),
        (5, "ValveBiped.Bip01_R_UpperArm"),
        (5, "ValveBiped.Bip01_R_Forearm"),
        (5, "ValveBiped.Bip01_R_Hand"),
        (6, "ValveBiped.Bip01_L_Thigh"),
        (6, "ValveBiped.Bip01_L_Calf"),
        (6, "ValveBiped.Bip01_L_Foot"),
        (7, "ValveBiped.Bip01_R_Thigh"),
        (7, "ValveBiped.Bip01_R_Calf"),
        (7, "ValveBiped.Bip01_R_Foot"),
    ]
    bname_to_idx = {b["name"]: b["idx"] for b in bones}
    lines = ['$hboxset "default"']
    for hg, bn in hbox_spec:
        bi = bname_to_idx[bn]
        if bn.endswith("_Hand"):
            side = "L" if "_L_" in bn else "R"
            rel_ids = [b["idx"] for b in bones if b["name"] == bn or f"_{side}_Finger" in b["name"]]
            mask = np.isin(b_idx[:, 0], rel_ids)
        elif bn.endswith("_Foot"):
            side = "L" if "_L_" in bn else "R"
            mask = np.isin(b_idx[:, 0], [bname_to_idx[bn], bname_to_idx[f"ValveBiped.Bip01_{side}_Toe0"]])
        else:
            mask = (b_idx[:, 0] == bi) & (b_w[:, 0] >= 0.35)
        pts = verts[mask]
        if len(pts) < 8:
            pts = verts[np.any((b_idx == bi) & (b_w >= 0.10), axis=1)]
        if len(pts) < 4:
            pts = verts[b_idx[:, 0] == bi]
        loc = (pts - world_pos[bi][None, :]) @ world_rot[bi]
        pmin = np.percentile(loc, 1.5, axis=0)
        pmax = np.percentile(loc, 98.5, axis=0)
        for ax in range(3):
            if pmax[ax] - pmin[ax] < 1.2:
                mid = 0.5 * (pmin[ax] + pmax[ax])
                pmin[ax], pmax[ax] = mid - 0.6, mid + 0.6
        lines.append(
            f'$hbox {hg} "{bn}" {pmin[0]:.2f} {pmin[1]:.2f} {pmin[2]:.2f} {pmax[0]:.2f} {pmax[1]:.2f} {pmax[2]:.2f}'
        )
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# 7. Fitted First-Person C-Arms SMD (Exact c_arms_citizen.mdl 43-Bone Rig)
# ---------------------------------------------------------------------------
def build_fitted_carms_smd(path, c_bones, body_bones, body_world_pos, body_world_rot, verts, normals, b_idx, b_w, tri_vidx, tri_uvs, tri_mats):
    """Slice arm+hand+finger triangles (arm_weight >= 0.55) and fit smoothly onto c_arms_citizen.mdl."""
    from mathutils import Euler, Matrix, Vector

    c_wpos, c_wrot = {}, {}
    c_t_arr = np.zeros((len(c_bones), 3), dtype=np.float64)
    c_rot_arr = np.zeros((len(c_bones), 3), dtype=np.float64)
    for b in c_bones:
        i = b["idx"]
        pos = Vector(b["pos"])
        rot = Euler(b["rot_xyz"], "XYZ").to_matrix()
        c_t_arr[i] = b["pos"]
        c_rot_arr[i] = b["rot_xyz"]
        p = b["parent"]
        if p == -1:
            c_wpos[b["name"]], c_wrot[b["name"]] = pos, rot
        else:
            pnm = c_bones[p]["name"]
            c_wpos[b["name"]] = c_wpos[pnm] + c_wrot[pnm] @ pos
            c_wrot[b["name"]] = c_wrot[pnm] @ rot

    b_name_to_idx = {b["name"]: b["idx"] for b in body_bones}
    c_name_to_idx = {b["name"]: b["idx"] for b in c_bones}
    arm_ids = [b["idx"] for b in body_bones if any(k in b["name"] for k in ("_UpperArm", "_Forearm", "_Hand", "_Finger"))]

    v_arm_w = np.zeros(len(verts), dtype=np.float64)
    for k in range(3):
        v_arm_w += np.where(np.isin(b_idx[:, k], arm_ids), b_w[:, k], 0.0)

    tri_mask = np.all(v_arm_w[tri_vidx] >= 0.55, axis=1)
    carms_tris = tri_vidx[tri_mask]
    carms_uvs = tri_uvs[tri_mask]
    carms_mats = tri_mats if isinstance(tri_mats, str) else [tri_mats[i] for i in np.where(tri_mask)[0]]

    child_pair = {}
    for side in ("L", "R"):
        child_pair[f"ValveBiped.Bip01_{side}_Clavicle"] = f"ValveBiped.Bip01_{side}_UpperArm"
        child_pair[f"ValveBiped.Bip01_{side}_UpperArm"] = f"ValveBiped.Bip01_{side}_Forearm"
        child_pair[f"ValveBiped.Bip01_{side}_Forearm"] = f"ValveBiped.Bip01_{side}_Hand"
        child_pair[f"ValveBiped.Bip01_{side}_Hand"] = f"ValveBiped.Bip01_{side}_Finger2"
        for fi in range(5):
            child_pair[f"ValveBiped.Bip01_{side}_Finger{fi}"] = f"ValveBiped.Bip01_{side}_Finger{fi}1"
            child_pair[f"ValveBiped.Bip01_{side}_Finger{fi}1"] = f"ValveBiped.Bip01_{side}_Finger{fi}2"

    M_map = np.zeros((len(body_bones), 4, 4), dtype=np.float64)
    R_map = np.zeros((len(body_bones), 3, 3), dtype=np.float64)
    b_to_c = np.zeros(len(body_bones), dtype=np.int32)
    for b in body_bones:
        bi = b["idx"]
        nm = b["name"]
        tgt = nm if nm in c_name_to_idx else "ValveBiped.Bip01_Spine4"
        b_to_c[bi] = c_name_to_idx[tgt]
        fp = Vector(body_world_pos[bi])
        fr = Matrix(body_world_rot[bi])
        Mf = Matrix.Translation(fp) @ fr.to_4x4()
        cp, cr = c_wpos[tgt], c_wrot[tgt]
        Mc = Matrix.Translation(cp) @ cr.to_4x4()
        sx, syz = 1.0, 1.12
        if nm in child_pair and nm in c_wpos and child_pair[nm] in c_wpos:
            ch = child_pair[nm]
            fl = (Vector(body_world_pos[b_name_to_idx[ch]]) - fp).length
            cl = (c_wpos[ch] - cp).length
            sx = cl / max(fl, 1e-4)
            syz = min(1.22, sx * 0.92) if ("_Finger" in nm or "_Hand" in nm) else 1.12
        elif nm.endswith("2") and "_Finger" in nm:
            pnm = nm[:-1] + "1"
            fl = (Vector(body_world_pos[b_name_to_idx[nm]]) - Vector(body_world_pos[b_name_to_idx[pnm]])).length
            cl = (c_wpos[nm] - c_wpos[pnm]).length
            sx = cl / max(fl, 1e-4)
            syz = min(1.20, sx * 0.92)
        S = Matrix.Diagonal((sx, syz, syz, 1.0))
        M_map[bi] = np.array(Mc @ S @ Mf.inverted(), dtype=np.float64)
        R_map[bi] = np.array(cr @ fr.transposed(), dtype=np.float64)

    n = len(verts)
    vh = np.hstack([verts, np.ones((n, 1))])
    out_v = np.zeros((n, 3), dtype=np.float64)
    out_n = np.zeros((n, 3), dtype=np.float64)
    c_bidx = np.zeros_like(b_idx)
    c_bw = np.zeros_like(b_w)
    for k in range(3):
        bi = b_idx[:, k]
        c_bidx[:, k] = b_to_c[bi]
        c_bw[:, k] = np.where(np.isin(bi, arm_ids), b_w[:, k], 0.0)
    wsum = c_bw.sum(axis=1, keepdims=True)
    for vi in np.where(wsum[:, 0] < 1e-5)[0]:
        c_bidx[vi, 0] = c_name_to_idx["ValveBiped.Bip01_L_UpperArm" if verts[vi, 0] >= 0 else "ValveBiped.Bip01_R_UpperArm"]
        c_bw[vi, 0] = 1.0
    c_bw /= np.maximum(c_bw.sum(axis=1, keepdims=True), 1e-8)

    for k in range(3):
        bi = b_idx[:, k]
        bw = c_bw[:, k][:, None]
        out_v += bw * np.einsum("nij,nj->ni", M_map[bi], vh)[:, :3]
        out_n += bw * np.einsum("nij,nj->ni", R_map[bi], normals)
    out_n /= np.maximum(np.linalg.norm(out_n, axis=1, keepdims=True), 1e-8)

    write_mesh_smd(path, c_bones, c_t_arr, c_rot_arr, out_v, out_n, carms_tris, carms_uvs, c_bidx, c_bw, carms_mats)
    return out_v, carms_tris


# ---------------------------------------------------------------------------
# 8. Exact Valve 14-Constraint Ragdoll QC, 4-MDL Compiler & Shared Lua Writer
# ---------------------------------------------------------------------------
VALVE_RAGDOLL_CONSTRAINTS = '''\t$mass 70.0
\t$inertia 10.00
\t$damping 0.01
\t$rotdamping 1.50
\t$rootbone "ValveBiped.Bip01_Pelvis"
\t$jointmerge "ValveBiped.Bip01_Pelvis" "ValveBiped.Bip01_Spine1"

\t$jointconstrain "ValveBiped.Bip01_Spine2" x limit -48 48 0
\t$jointconstrain "ValveBiped.Bip01_Spine2" y limit -25 25 0
\t$jointconstrain "ValveBiped.Bip01_Spine2" z limit -25 50 0

\t$jointconstrain "ValveBiped.Bip01_R_UpperArm" x limit -39 39 0
\t$jointconstrain "ValveBiped.Bip01_R_UpperArm" y limit -79 95 0
\t$jointconstrain "ValveBiped.Bip01_R_UpperArm" z limit -93 23 0

\t$jointconstrain "ValveBiped.Bip01_L_UpperArm" x limit -30 30 0
\t$jointconstrain "ValveBiped.Bip01_L_UpperArm" y limit -95 84 0
\t$jointconstrain "ValveBiped.Bip01_L_UpperArm" z limit -86 26 0

\t$jointconstrain "ValveBiped.Bip01_L_Forearm" x limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_L_Forearm" y limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_L_Forearm" z limit -149 4 0

\t$jointconstrain "ValveBiped.Bip01_L_Hand" x limit -37 37 0
\t$jointconstrain "ValveBiped.Bip01_L_Hand" y limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_L_Hand" z limit -57 59 0

\t$jointconstrain "ValveBiped.Bip01_R_Forearm" x limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_R_Forearm" y limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_R_Forearm" z limit -149 4 0

\t$jointconstrain "ValveBiped.Bip01_R_Hand" x limit -60 60 0
\t$jointconstrain "ValveBiped.Bip01_R_Hand" y limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_R_Hand" z limit -57 70 0

\t$jointconstrain "ValveBiped.Bip01_R_Thigh" x limit -12 12 0
\t$jointconstrain "ValveBiped.Bip01_R_Thigh" y limit -8 75 0
\t$jointconstrain "ValveBiped.Bip01_R_Thigh" z limit -97 32 0

\t$jointconstrain "ValveBiped.Bip01_R_Calf" x limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_R_Calf" y limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_R_Calf" z limit -12 126 0

\t$jointconstrain "ValveBiped.Bip01_Head1" x limit -20 20 0
\t$jointconstrain "ValveBiped.Bip01_Head1" y limit -25 25 0
\t$jointconstrain "ValveBiped.Bip01_Head1" z limit -13 30 0

\t$jointconstrain "ValveBiped.Bip01_L_Thigh" x limit -12 12 0
\t$jointconstrain "ValveBiped.Bip01_L_Thigh" y limit -73 6 0
\t$jointconstrain "ValveBiped.Bip01_L_Thigh" z limit -93 30 0

\t$jointconstrain "ValveBiped.Bip01_L_Calf" x limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_L_Calf" y limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_L_Calf" z limit -8 126 0

\t$jointconstrain "ValveBiped.Bip01_L_Foot" x limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_L_Foot" y limit -19 19 0
\t$jointconstrain "ValveBiped.Bip01_L_Foot" z limit -15 35 0

\t$jointconstrain "ValveBiped.Bip01_R_Foot" x limit 0 0 0
\t$jointconstrain "ValveBiped.Bip01_R_Foot" y limit -25 6 0
\t$jointconstrain "ValveBiped.Bip01_R_Foot" z limit -15 35 0

\t$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_R_Thigh"
\t$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_L_Thigh"
\t$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_R_Thigh"
\t$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_L_Thigh"
\t$jointcollide "ValveBiped.Bip01_R_Foot" "ValveBiped.Bip01_L_Calf"
\t$jointcollide "ValveBiped.Bip01_L_Foot" "ValveBiped.Bip01_R_Calf"
\t$jointcollide "ValveBiped.Bip01_L_Foot" "ValveBiped.Bip01_R_Foot"
\t$jointcollide "ValveBiped.Bip01_R_Calf" "ValveBiped.Bip01_L_Calf"
\t$jointcollide "ValveBiped.Bip01_R_Thigh" "ValveBiped.Bip01_L_Thigh"
\t$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_Spine2"
\t$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_Spine2"
\t$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_Pelvis"
\t$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_Pelvis"
'''


def make_body_qc(
    mdl_rel,
    cdmaterials_rel,
    ref_smd,
    phys_smd,
    hbox_qci,
    anim_ref_smd,
    anim_prop_smd,
    include_models,
    eye_loc=(3.8, -3.0, 0.0),
    mouth_loc=(1.2, -5.0, 0.0),
):
    inc_str = "\n".join(f'$includemodel "{m}"' for m in include_models)
    return f'''$modelname "{mdl_rel}"

$bodygroup "body"
{{
\tstudio "{ref_smd}"
}}

$surfaceprop "flesh"
$contents "solid"
$mostlyopaque
$illumposition 0 0 35
$eyeposition 0 0 64

$cdmaterials "{cdmaterials_rel}"

$attachment "eyes" "ValveBiped.Bip01_Head1" {eye_loc[0]:.3f} {eye_loc[1]:.3f} {eye_loc[2]:.3f} rotate 0 -80.1 -90
$attachment "mouth" "ValveBiped.Bip01_Head1" {mouth_loc[0]:.3f} {mouth_loc[1]:.3f} {mouth_loc[2]:.3f} rotate 0 -80 -90
$attachment "chest" "ValveBiped.Bip01_Spine2" 5 4 0 rotate 0 90 90
$attachment "forward" "ValveBiped.forward" 0 0 0 rotate 0 0 0
$attachment "anim_attachment_RH" "ValveBiped.Anim_Attachment_RH" 0 0 0 rotate -90 -90 0
$attachment "anim_attachment_LH" "ValveBiped.Anim_Attachment_LH" 0 0 0 rotate -90 -90 0
$attachment "anim_attachment_head" "ValveBiped.Bip01_Head1" 0 0 0 rotate -90 -90 0
$attachment "lefthand" "ValveBiped.Bip01_L_Hand" 0 0 0 rotate 0 0 0
$attachment "zipline" "ValveBiped.Bip01_Spine4" 3 -4 0 rotate 0 0 0
$attachment "beam_damage" "ValveBiped.Bip01_Spine2" 0 0 0 rotate 0 0 0

$cbox 0 0 0 0 0 0
$bbox -13 -13 0 13 13 70

$include "{hbox_qci}"

$ikchain "rhand" "ValveBiped.Bip01_R_Hand" knee 0.707 0.707 0
$ikchain "lhand" "ValveBiped.Bip01_L_Hand" knee 0.707 0.707 0
$ikchain "rfoot" "ValveBiped.Bip01_R_Foot" knee 0.707 -0.707 0
$ikchain "lfoot" "ValveBiped.Bip01_L_Foot" knee 0.707 -0.707 0
$ikautoplaylock "rfoot" 1.0 0.1
$ikautoplaylock "lfoot" 1.0 0.1

$sequence "reference" "{anim_ref_smd}" fps 1
$animation "a_proportions" "{anim_prop_smd}" subtract "reference" 0
$sequence "proportions" "a_proportions" predelta autoplay
$sequence "ragdoll" {{
\t"{anim_prop_smd}"
\tactivity "ACT_DIERAGDOLL" 1
\tfadein 0.2
\tfadeout 0.2
\tfps 30
}}

{inc_str}

$collisionjoints "{phys_smd}"
{{
{VALVE_RAGDOLL_CONSTRAINTS}
}}
'''


def compile_qc_and_assert_phy(studiomdl_exe, game_dir, qc_path, expect_phy=True):
    """Run StudioMDL on qc_path and raise immediately on failure or missing convex collision."""
    res = subprocess.run([studiomdl_exe, "-game", game_dir, "-nop4", qc_path], capture_output=True, text=True, cwd=os.path.dirname(qc_path))
    if res.returncode != 0 or "ERROR:" in res.stdout or "EXCEPTION_ACCESS_VIOLATION" in res.stdout:
        raise RuntimeError(f"StudioMDL failed on {qc_path}:\n{res.stdout}\n{res.stderr}")
    if expect_phy and "Collision model completed." not in res.stdout:
        raise RuntimeError(f"StudioMDL did not build ragdoll .phy for {qc_path}:\n{res.stdout}")
    return res.stdout


def move_compiled_models(game_dir, addon_dir, rel_subdir):
    """Move compiled MDL/VVD/VTX/PHY files from <game_dir>/models/<rel_subdir> into <addon_dir>/models/<rel_subdir>."""
    parts = [p for p in rel_subdir.replace("\\", "/").split("/") if p]
    src_dir = os.path.join(game_dir, "models", *parts)
    dst_dir = os.path.join(addon_dir, "models", *parts)
    os.makedirs(dst_dir, exist_ok=True)
    moved = []
    for fn in os.listdir(src_dir):
        src = os.path.join(src_dir, fn)
        dst = os.path.join(dst_dir, fn)
        if os.path.isfile(src):
            shutil.move(src, dst)
            moved.append(fn)
    try:
        os.rmdir(src_dir)
    except OSError:
        pass
    return moved


def write_shared_lua_and_addon_json(addon_dir, char_id, display_name, category, rel_subdir=None, npc_icon_id=None, title=None):
    """Write strictly SHARED lua/autorun/<id>_playermodel.lua (NO `if SERVER then return end`!) + addon.json."""
    sub = (rel_subdir or char_id).strip("/\\")
    icon_id = npc_icon_id or char_id
    lua_dir = os.path.join(addon_dir, "lua", "autorun")
    os.makedirs(lua_dir, exist_ok=True)
    lua_path = os.path.join(lua_dir, f"{char_id}_playermodel.lua")

    # CRITICAL: Runs on BOTH SERVER and CLIENT so GMod accepts playermodel switching AND NPC spawning!
    lua_txt = f'''-- {display_name} Playermodel, First-Person C-Arms, Friendly & Hostile NPCs
-- NOTE: Must run SHARED (both SERVER and CLIENT) — do NOT wrap in `if SERVER then return end`!

player_manager.AddValidModel( "{display_name}", "models/{sub}/{char_id}_pm.mdl" )
list.Set( "PlayerOptionsModel", "{display_name}", "models/{sub}/{char_id}_pm.mdl" )
player_manager.AddValidHands( "{display_name}", "models/{sub}/{char_id}_c_arms.mdl", 0, "00000000" )

local Category = "{category}"

list.Set( "NPC", "npc_{icon_id}_friendly", {{
\tName = "{display_name} (Friendly)",
\tClass = "npc_citizen",
\tModel = "models/{sub}/{char_id}_npc_friendly.mdl",
\tHealth = "100",
\tCategory = Category,
\tIconOverride = "entities/npc_{icon_id}_friendly.png",
\tKeyValues = {{
\t\tcitizentype = 4,
\t\tSquadName = "resistance"
\t}},
\tWeapons = {{
\t\t"weapon_pistol",
\t\t"weapon_smg1",
\t\t"weapon_ar2",
\t\t"weapon_shotgun",
\t\t"weapon_rpg"
\t}}
}} )

list.Set( "NPC", "npc_{icon_id}_hostile", {{
\tName = "{display_name} (Hostile)",
\tClass = "npc_combine_s",
\tModel = "models/{sub}/{char_id}_npc_hostile.mdl",
\tHealth = "100",
\tCategory = Category,
\tIconOverride = "entities/npc_{icon_id}_hostile.png",
\tKeyValues = {{
\t\tSquadName = "overwatch",
\t\tNumgrenades = 5
\t}},
\tWeapons = {{
\t\t"weapon_smg1",
\t\t"weapon_ar2",
\t\t"weapon_shotgun"
\t}}
}} )
'''
    with open(lua_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(lua_txt)

    addon_json_path = os.path.join(addon_dir, "addon.json")
    addon_meta = {
        "title": title or f"{display_name} Playermodel & NPCs",
        "type": "model",
        "tags": ["cartoon", "fun"],
        "ignore": ["*.glb", "*.fbx", "*.blend", "*.blend1", "*.zip", "*.psd", "*_rigged_export/*"],
    }
    with open(addon_json_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(addon_meta, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return lua_path, addon_json_path
