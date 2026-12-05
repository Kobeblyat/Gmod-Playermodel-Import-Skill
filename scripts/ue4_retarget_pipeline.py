#!/usr/bin/env python3
"""UE4 / Game-Rigged Character -> Garry's Mod Production Porting Pipeline (v2.0).

Converts a pre-rigged UE4 Mannequin .blend character into a complete,
production-ready Garry's Mod character pack:
  - Playermodel:   models/<subdir>/<id>_pm.mdl       (m_anm.mdl or f_anm.mdl)
  - Friendly NPC:  models/<subdir>/<id>_npc_friendly.mdl (male_shared or female_shared)
  - Hostile NPC:   models/<subdir>/<id>_npc_hostile.mdl  (combine_soldier_anims.mdl + m_anm rig)
  - C-Arms:        models/<subdir>/<id>_c_arms.mdl   (fitted onto exact c_arms_citizen.mdl 43-bone rig)
  - Source VTF/VMT materials (linear-space Blender node evaluator, DirectX BC5 normal reconstruction,
    gentle AO bake, verified _HSR.Alpha hair/beard alphatest, smart glass translucency, <=1024 POT cap)
  - 15-solid mathematically convex ragdoll .phy + 17 tight $hbox hitboxes + 4 IK chains + 10 attachments
  - 6 true-axis pose stress-test renders + C-Arms render + Physics hull overlay
  - Automated 512x512 Friendly & Hostile Spawnmenu UI icons (collision-free per-worker temp render)

Usage:
  blender.exe --background --python scripts/ue4_retarget_pipeline.py -- \
    --blend "path/to/char.blend" --char-id ajax --pack-id my_pack --gender male \
    --addon-dir "path/to/garrysmod/addons/my_pack" --game-dir "path/to/garrysmod" \
    --work-dir "path/to/work_ajax"
"""

import argparse
import collections
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
from vpk_mdl_utils import extract_vpk_file, load_mdl_bones, read_vpk_dir


# ---------------------------------------------------------------------------
# CLI Parsing
# ---------------------------------------------------------------------------
def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    p = argparse.ArgumentParser(description="Port pre-rigged UE4 .blend character to GMod PM/NPC/C-Arms.")
    p.add_argument("--blend", required=True, help="Input .blend file path")
    p.add_argument("--char-id", required=True, help="Short lowercase ASCII ID (e.g. ajax, doss, viper)")
    p.add_argument("--pack-id", default="", help="Optional pack subfolder under models/ & materials/models/ (e.g. my_pack)")
    p.add_argument("--gender", choices=("male", "female"), default="male")
    p.add_argument("--target-height", type=float, default=70.0, help="Target total height in HU (default 70.0)")
    p.add_argument("--x-cluster-target", type=float, default=None, help="Optional world X center to filter duplicates")
    p.add_argument("--x-cluster-radius", type=float, default=1.2, help="Radius around x-cluster-target (default 1.2m)")
    p.add_argument("--exclude-meshes", default="", help="Optional regex to exclude mesh object names")
    p.add_argument("--max-vvd-verts", type=int, default=55000, help="Trigger smart decimation only if est VVD verts exceed this")
    p.add_argument("--max-tris", type=int, default=0, help="Optional hard tri cap (0 = disabled; VVD vert cap still guards 65k)")
    p.add_argument("--work-dir", required=True, help="Isolated per-character working directory")
    p.add_argument("--addon-dir", required=True, help="Target Garry's Mod addon directory")
    p.add_argument("--game-dir", required=True, help="Garry's Mod garrysmod/ directory containing garrysmod_dir.vpk")
    p.add_argument("--bin-dir", default="", help="Garry's Mod bin/ directory (auto-inferred from --game-dir if omitted)")
    p.add_argument("--valve-refs", default="", help="Optional cached valve_refs.json (auto-extracted from VPK if omitted)")
    p.add_argument("--bust-frac", type=float, default=0.56, help="NPC icon vertical bust fraction (default 0.56)")
    p.add_argument("--skip-icons", action="store_true")
    p.add_argument("--skip-previews", action="store_true")
    return p.parse_args(argv)


def load_or_extract_valve_refs(game_dir, valve_refs_path, work_dir):
    """Load cached valve_refs.json or extract m_anm, f_anm, and c_arms_citizen directly from garrysmod_dir.vpk."""
    if valve_refs_path and os.path.exists(valve_refs_path):
        with open(valve_refs_path, "r", encoding="utf-8") as f:
            return json.load(f)
    vpk_path = os.path.join(game_dir, "garrysmod_dir.vpk")
    if not os.path.exists(vpk_path):
        raise FileNotFoundError(f"Could not find {vpk_path}; pass --game-dir or --valve-refs")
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
    cache_p = os.path.join(work_dir, "valve_refs.json")
    with open(cache_p, "w", encoding="utf-8") as f:
        json.dump(refs, f)
    print(f"  Extracted Valve reference skeletons from VPK -> {cache_p}")
    return refs


# ---------------------------------------------------------------------------
# Color Space & Image Utilities (Pure NumPy, zero PIL dependency)
# ---------------------------------------------------------------------------
def srgb_to_linear(x):
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(x):
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * (x ** (1.0 / 2.4)) - 0.055)


def nearest_pot(n, lo=32, hi=1024):
    if n <= lo:
        return lo
    p = lo
    while p * 2 <= hi and p < n:
        p *= 2
    return min(p, hi)


def resize_rgba(arr, dst_h, dst_w):
    """Bilinear resize of float32 (H, W, C) array."""
    src_h, src_w, c = arr.shape
    if src_h == dst_h and src_w == dst_w:
        return arr
    y = np.linspace(0.0, src_h - 1.0, dst_h, dtype=np.float32)
    x = np.linspace(0.0, src_w - 1.0, dst_w, dtype=np.float32)
    y0 = np.floor(y).astype(np.int32)
    x0 = np.floor(x).astype(np.int32)
    y1 = np.minimum(y0 + 1, src_h - 1)
    x1 = np.minimum(x0 + 1, src_w - 1)
    wy = (y - y0)[:, None, None]
    wx = (x - x0)[None, :, None]
    top = arr[y0][:, x0] * (1.0 - wx) + arr[y0][:, x1] * wx
    bot = arr[y1][:, x0] * (1.0 - wx) + arr[y1][:, x1] * wx
    return (top * (1.0 - wy) + bot * wy).astype(np.float32)


def read_blender_image_rgba(img):
    """Return float32 (H, W, 4) in Blender bottom-up row order."""
    w, h = img.size[0], img.size[1]
    if w == 0 or h == 0:
        return None
    buf = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(buf)
    return buf.reshape((h, w, 4))


def write_tga_rgba(path, rgba_bottom_up):
    """Write uncompressed 32-bit bottom-up BGRA TGA (native format expected by Valve vtex.exe)."""
    h, w, c = rgba_bottom_up.shape
    assert c == 4
    arr = np.clip(np.round(rgba_bottom_up * 255.0), 0, 255).astype(np.uint8)
    bgra = arr[:, :, [2, 1, 0, 3]]
    # TGA header: 18 bytes, image_type=2 (uncompressed true-color), bpp=32, descriptor=8 (bottom-left, 8-bit alpha)
    hdr = struct.pack("<BBBHHBHHHHBB", 0, 0, 2, 0, 0, 0, 0, 0, w, h, 32, 8)
    with open(path, "wb") as f:
        f.write(hdr)
        f.write(bgra.tobytes())


def write_tga_rgb(path, rgb_bottom_up):
    """Write uncompressed 24-bit bottom-up BGR TGA (compiles to DXT1 in vtex.exe)."""
    h, w, c = rgb_bottom_up.shape
    assert c == 3
    arr = np.clip(np.round(rgb_bottom_up * 255.0), 0, 255).astype(np.uint8)
    bgr = arr[:, :, [2, 1, 0]]
    hdr = struct.pack("<BBBHHBHHHHBB", 0, 0, 2, 0, 0, 0, 0, 0, w, h, 24, 0)
    with open(path, "wb") as f:
        f.write(hdr)
        f.write(bgr.tobytes())


def rgb_to_hsv_np(rgb):
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    maxc = np.maximum(np.maximum(r, g), b)
    minc = np.minimum(np.minimum(r, g), b)
    v = maxc
    deltac = maxc - minc
    s = np.where(maxc > 1e-7, deltac / np.maximum(maxc, 1e-7), 0.0)
    h = np.zeros_like(maxc)
    mask = deltac > 1e-7
    rc = np.where(mask, (maxc - r) / np.maximum(deltac, 1e-7), 0.0)
    gc = np.where(mask, (maxc - g) / np.maximum(deltac, 1e-7), 0.0)
    bc = np.where(mask, (maxc - b) / np.maximum(deltac, 1e-7), 0.0)
    h = np.where(mask & (r == maxc), bc - gc, h)
    h = np.where(mask & (g == maxc), 2.0 + rc - bc, h)
    h = np.where(mask & (b == maxc), 4.0 + gc - rc, h)
    h = (h / 6.0) % 1.0
    return np.stack([h, s, v], axis=-1)


def hsv_to_rgb_np(hsv):
    h, s, v = hsv[:, :, 0] % 1.0, np.clip(hsv[:, :, 1], 0.0, 1.0), np.maximum(hsv[:, :, 2], 0.0)
    i = np.floor(h * 6.0).astype(np.int32)
    f = (h * 6.0) - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    i = i % 6
    r = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [v, q, p, p, t, v])
    g = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [t, v, v, q, p, p])
    b = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5], [p, p, t, v, v, q])
    return np.stack([r, g, b], axis=-1).astype(np.float32)


# ---------------------------------------------------------------------------
# Blender Shader Node Graph Evaluator (Linear Space)
# ---------------------------------------------------------------------------
class NodeGraphEvaluator:
    """Evaluates Blender Principled BSDF upstream shader nodes in linear RGB space."""

    def __init__(self, mat, target_h, target_w):
        self.mat = mat
        self.h = target_h
        self.w = target_w
        self._img_cache = {}
        self._eval_cache = {}

    def _const_rgb(self, rgb3):
        out = np.empty((self.h, self.w, 3), dtype=np.float32)
        out[:, :, 0] = rgb3[0]
        out[:, :, 1] = rgb3[1]
        out[:, :, 2] = rgb3[2]
        return out

    def _const_scalar(self, val):
        return np.full((self.h, self.w, 1), float(val), dtype=np.float32)

    def _get_image(self, img):
        if img is None:
            return None
        key = img.name
        if key not in self._img_cache:
            raw = read_blender_image_rgba(img)
            if raw is None:
                self._img_cache[key] = None
            else:
                self._img_cache[key] = resize_rgba(raw, self.h, self.w)
        return self._img_cache[key]

    def _to_rgb(self, arr):
        if arr.shape[2] == 3:
            return arr
        if arr.shape[2] == 1:
            return np.repeat(arr, 3, axis=2)
        return arr[:, :, :3]

    def _to_scalar(self, arr):
        if arr.shape[2] == 1:
            return arr
        return (0.2126 * arr[:, :, 0:1] + 0.7152 * arr[:, :, 1:2] + 0.0722 * arr[:, :, 2:3]).astype(np.float32)

    def eval_input(self, sock, want_rgb=True, ao_soften=False):
        if not sock.is_linked:
            dv = sock.default_value
            if hasattr(dv, "__len__"):
                arr = self._const_rgb((float(dv[0]), float(dv[1]), float(dv[2])))
                return arr if want_rgb else self._to_scalar(arr)
            val = float(dv)
            return self._const_rgb((val, val, val)) if want_rgb else self._const_scalar(val)
        from_sock = sock.links[0].from_socket
        val = self.eval_socket(from_sock, ao_soften=ao_soften)
        return self._to_rgb(val) if want_rgb else self._to_scalar(val)

    def _is_ao_socket(self, sock):
        """Check whether an input socket originates from a MAR/MA Green channel (AO)."""
        if not sock.is_linked:
            return False
        n = sock.links[0].from_node
        fs = sock.links[0].from_socket
        if n.type in ("SEPARATE_COLOR", "SEPARATE_RGB") and fs.name in ("Green", "G"):
            if n.inputs[0].is_linked:
                src = n.inputs[0].links[0].from_node
                if src.type == "TEX_IMAGE" and src.image:
                    nm = src.image.name.upper()
                    if "_MAR" in nm or "_MA." in nm or nm.endswith("_MA"):
                        return True
        return False

    def eval_socket(self, out_sock, ao_soften=False):
        node = out_sock.node
        key = (node.name, out_sock.name, ao_soften)
        if key in self._eval_cache:
            return self._eval_cache[key]

        res = self._eval_socket_uncached(node, out_sock, ao_soften)
        self._eval_cache[key] = res
        return res

    def _eval_socket_uncached(self, node, out_sock, ao_soften):
        t = node.type
        if t == "TEX_IMAGE":
            arr = self._get_image(node.image)
            if arr is None:
                return self._const_rgb((1.0, 1.0, 1.0)) if out_sock.name != "Alpha" else self._const_scalar(1.0)
            if out_sock.name == "Alpha":
                return arr[:, :, 3:4].copy()
            rgb = arr[:, :, :3].copy()
            cs = node.image.colorspace_settings.name if node.image else "sRGB"
            if cs == "sRGB":
                rgb = srgb_to_linear(rgb)
            return rgb

        if t == "VALTORGB":
            fac = self.eval_input(node.inputs[0], want_rgb=False, ao_soften=ao_soften)[:, :, 0]
            # Build exact 256-step LUT from Blender's native ColorRamp evaluator
            lut_rgb = np.zeros((256, 3), dtype=np.float32)
            lut_a = np.zeros((256, 1), dtype=np.float32)
            for i in range(256):
                c = node.color_ramp.evaluate(i / 255.0)
                lut_rgb[i] = (c[0], c[1], c[2])
                lut_a[i, 0] = c[3]
            idx = np.clip(np.round(fac * 255.0).astype(np.int32), 0, 255)
            if out_sock.name == "Alpha":
                return lut_a[idx]
            return lut_rgb[idx]

        if t == "HUE_SAT":
            h_shift = float(node.inputs[0].default_value) - 0.5
            s_mult = float(node.inputs[1].default_value)
            v_mult = float(node.inputs[2].default_value)
            fac = float(node.inputs[3].default_value)
            col = self.eval_input(node.inputs[4], want_rgb=True, ao_soften=ao_soften)
            hsv = rgb_to_hsv_np(col)
            hsv[:, :, 0] = (hsv[:, :, 0] + h_shift) % 1.0
            hsv[:, :, 1] = np.clip(hsv[:, :, 1] * s_mult, 0.0, 1.0)
            hsv[:, :, 2] = hsv[:, :, 2] * v_mult
            out = hsv_to_rgb_np(hsv)
            return np.clip(col * (1.0 - fac) + out * fac, 0.0, 4.0)

        if t == "MIX_RGB":
            # Critical fix from Bernard/Doss/Kurt: if Color2 is unlinked on Multiply, ignore it!
            fac_s = node.inputs[0]
            c1_s = node.inputs[1]
            c2_s = node.inputs[2]
            c1 = self.eval_input(c1_s, want_rgb=True, ao_soften=ao_soften)
            if not c2_s.is_linked and node.blend_type == "MULTIPLY":
                return c1
            fac = self.eval_input(fac_s, want_rgb=False, ao_soften=ao_soften)
            c2 = self.eval_input(c2_s, want_rgb=True, ao_soften=ao_soften)
            if ao_soften and node.blend_type == "MULTIPLY" and self._is_ao_socket(c2_s):
                # Gentle AO bake for Source Engine: diffuse * (0.45 + 0.55 * ao)
                ao = np.clip(c2, 0.0, 1.0)
                return c1 * (0.45 + 0.55 * ao)
            if node.blend_type == "MULTIPLY":
                blended = c1 * c2
            elif node.blend_type == "ADD":
                blended = c1 + c2
            elif node.blend_type == "SCREEN":
                blended = 1.0 - (1.0 - c1) * (1.0 - c2)
            elif node.blend_type == "OVERLAY":
                blended = np.where(c1 < 0.5, 2.0 * c1 * c2, 1.0 - 2.0 * (1.0 - c1) * (1.0 - c2))
            else:
                blended = c2
            return c1 * (1.0 - fac) + blended * fac

        if t == "MIX":
            dtype = getattr(node, "data_type", "RGBA")
            if dtype == "RGBA":
                fac_s = node.inputs[0]
                c1_s = node.inputs[6]
                c2_s = node.inputs[7]
                c1 = self.eval_input(c1_s, want_rgb=True, ao_soften=ao_soften)
                if not c2_s.is_linked and node.blend_type == "MULTIPLY":
                    return c1
                fac = self.eval_input(fac_s, want_rgb=False, ao_soften=ao_soften)
                c2 = self.eval_input(c2_s, want_rgb=True, ao_soften=ao_soften)
                if ao_soften and node.blend_type == "MULTIPLY" and self._is_ao_socket(c2_s):
                    return c1 * (0.45 + 0.55 * np.clip(c2, 0.0, 1.0))
                blended = (c1 * c2) if node.blend_type == "MULTIPLY" else c2
                return c1 * (1.0 - fac) + blended * fac
            else:
                fac = self.eval_input(node.inputs[0], want_rgb=False)
                a = self.eval_input(node.inputs[2], want_rgb=False)
                b = self.eval_input(node.inputs[3], want_rgb=False)
                return a * (1.0 - fac) + b * fac

        if t in ("SEPARATE_COLOR", "SEPARATE_RGB"):
            rgb = self.eval_input(node.inputs[0], want_rgb=True, ao_soften=ao_soften)
            if out_sock.name in ("Red", "R"):
                return rgb[:, :, 0:1].copy()
            if out_sock.name in ("Green", "G"):
                return rgb[:, :, 1:2].copy()
            return rgb[:, :, 2:3].copy()

        if t in ("COMBINE_COLOR", "COMBINE_RGB"):
            r = self.eval_input(node.inputs[0], want_rgb=False)
            g = self.eval_input(node.inputs[1], want_rgb=False)
            b = self.eval_input(node.inputs[2], want_rgb=False)
            return np.concatenate([r, g, b], axis=2)

        if t == "INVERT":
            fac = self.eval_input(node.inputs[0], want_rgb=False)
            col = self.eval_input(node.inputs[1], want_rgb=True)
            return col * (1.0 - fac) + (1.0 - col) * fac

        if t == "BRIGHTCONTRAST":
            col = self.eval_input(node.inputs[0], want_rgb=True, ao_soften=ao_soften)
            br = float(node.inputs[1].default_value)
            co = float(node.inputs[2].default_value)
            a = 1.0 + co
            b = br - co * 0.5
            return np.clip(col * a + b, 0.0, 4.0)

        if t == "GAMMA":
            col = np.maximum(self.eval_input(node.inputs[0], want_rgb=True, ao_soften=ao_soften), 0.0)
            gm = max(float(node.inputs[1].default_value), 1e-4)
            return col ** gm

        if t == "RGBTOBW":
            col = self.eval_input(node.inputs[0], want_rgb=True, ao_soften=ao_soften)
            return self._to_scalar(col)

        if t == "MATH":
            a = self.eval_input(node.inputs[0], want_rgb=False)
            b = self.eval_input(node.inputs[1], want_rgb=False) if len(node.inputs) > 1 else self._const_scalar(0.0)
            op = node.operation
            if op == "ADD":
                r = a + b
            elif op == "SUBTRACT":
                r = a - b
            elif op == "MULTIPLY":
                r = a * b
            elif op == "DIVIDE":
                r = a / np.where(np.abs(b) > 1e-6, b, 1.0)
            elif op == "POWER":
                r = np.maximum(a, 0.0) ** b
            elif op == "MINIMUM":
                r = np.minimum(a, b)
            elif op == "MAXIMUM":
                r = np.maximum(a, b)
            elif op == "GREATER_THAN":
                r = (a > b).astype(np.float32)
            elif op == "LESS_THAN":
                r = (a < b).astype(np.float32)
            else:
                r = a
            if getattr(node, "use_clamp", False):
                r = np.clip(r, 0.0, 1.0)
            return r

        if t == "MAP_RANGE":
            v = self.eval_input(node.inputs[0], want_rgb=False)
            fmin = float(node.inputs[1].default_value)
            fmax = float(node.inputs[2].default_value)
            tmin = float(node.inputs[3].default_value)
            tmax = float(node.inputs[4].default_value)
            denom = (fmax - fmin) if abs(fmax - fmin) > 1e-6 else 1.0
            r = tmin + (v - fmin) / denom * (tmax - tmin)
            if getattr(node, "clamp", True):
                lo, hi = min(tmin, tmax), max(tmin, tmax)
                r = np.clip(r, lo, hi)
            return r

        if t == "CLAMP":
            v = self.eval_input(node.inputs[0], want_rgb=False)
            lo = float(node.inputs[1].default_value)
            hi = float(node.inputs[2].default_value)
            return np.clip(v, lo, hi)

        if t == "RGB":
            c = out_sock.default_value
            return self._const_rgb((float(c[0]), float(c[1]), float(c[2])))

        if t == "VALUE":
            return self._const_scalar(float(out_sock.default_value))

        # Fallback: pass through first linked input if any
        for inp in node.inputs:
            if inp.is_linked:
                return self.eval_input(inp, want_rgb=True, ao_soften=ao_soften)
        return self._const_rgb((0.5, 0.5, 0.5))


def find_principled_bsdf(mat):
    if not mat or not mat.node_tree:
        return None
    for n in mat.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED":
            return n
    return None


def trace_upstream_images(sock, visited=None):
    """Collect (tex_image_node, saw_invert) upstream of a socket."""
    if visited is None:
        visited = set()
    out = []
    if not sock or not sock.is_linked:
        return out
    n = sock.links[0].from_node
    if n.name in visited:
        return out
    visited.add(n.name)
    if n.type == "TEX_IMAGE" and n.image:
        out.append((n, False))
        return out
    saw_inv = n.type == "INVERT"
    for inp in n.inputs:
        for img_n, child_inv in trace_upstream_images(inp, visited):
            out.append((img_n, saw_inv or child_inv))
    return out


def find_extra_image(mat, patterns):
    """Find any TEX_IMAGE node in mat whose image name matches one of regex patterns."""
    if not mat or not mat.node_tree:
        return None
    for n in mat.node_tree.nodes:
        if n.type == "TEX_IMAGE" and n.image:
            nm = n.image.name
            for pat in patterns:
                if re.search(pat, nm, re.I):
                    return n.image
    return None


def make_short_mat_name(char_id, idx, orig_name):
    """Generate clean, unique ASCII Source material name <= 28 chars."""
    # Strip common UE4 boilerplate prefixes
    s = re.sub(r"^MI_Chr_(?:Boss_|M01_|F01_)?", "", orig_name, flags=re.I)
    s = re.sub(r"_(?:INT|Lobby|Game|Skin|01|02|03)\b", "", s, flags=re.I)
    s = re.sub(r"\.\d+$", "", s)
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()
    if not s:
        s = f"mat{idx:02d}"
    s = s[:14].strip("_")
    return f"{char_id}_{idx:02d}_{s}"


def compile_material_to_source(mat, short_name, rel_subdir, work_tex_dir, out_mat_dir, vtex_exe, game_dir):
    """Evaluate Blender shader graph -> *_d/n/e.tga -> vtex.exe -> VTF + VMT.

    Returns dict with compiled preview images (for clean rigged.blend binding) and metadata.
    """
    bsdf = find_principled_bsdf(mat)
    mat_lower = mat.name.lower()

    # Determine native resolution from primary diffuse/alpha/normal images (capped at POT <= 1024)
    cand_sizes = []
    if bsdf:
        for sname in ("Base Color", "Alpha"):
            if sname in bsdf.inputs:
                for img_n, _ in trace_upstream_images(bsdf.inputs[sname]):
                    if img_n.image and img_n.image.size[0] > 0:
                        cand_sizes.append(max(img_n.image.size[0], img_n.image.size[1]))
    if not cand_sizes:
        # Check any image in node tree
        if mat.node_tree:
            for n in mat.node_tree.nodes:
                if n.type == "TEX_IMAGE" and n.image and n.image.size[0] > 0:
                    cand_sizes.append(max(n.image.size[0], n.image.size[1]))
    raw_dim = max(cand_sizes) if cand_sizes else 256
    dim = nearest_pot(raw_dim, lo=64, hi=1024)

    ev = NodeGraphEvaluator(mat, dim, dim)

    # 1. Evaluate Base Color (linear -> sRGB)
    if bsdf and "Base Color" in bsdf.inputs:
        bc_sock = bsdf.inputs["Base Color"]
        bc_lin = ev.eval_input(bc_sock, want_rgb=True, ao_soften=True)
        bc_linked = bc_sock.is_linked
    else:
        bc_lin = np.full((dim, dim, 3), 0.5, dtype=np.float32)
        bc_linked = False

    # Check Transmission (Blender 4/5 uses "Transmission Weight", older uses "Transmission")
    trans = 0.0
    if bsdf:
        for tname in ("Transmission Weight", "Transmission"):
            if tname in bsdf.inputs:
                trans = float(bsdf.inputs[tname].default_value)
                break

    # 2. Evaluate Alpha
    if bsdf and "Alpha" in bsdf.inputs:
        a_sock = bsdf.inputs["Alpha"]
        alpha_arr = np.clip(ev.eval_input(a_sock, want_rgb=False)[:, :, 0], 0.0, 1.0)
        a_linked = a_sock.is_linked
    else:
        alpha_arr = np.ones((dim, dim), dtype=np.float32)
        a_linked = False

    a_min, a_max, a_mean, a_std = (
        float(alpha_arr.min()),
        float(alpha_arr.max()),
        float(alpha_arr.mean()),
        float(alpha_arr.std()),
    )

    is_glass_name = bool(re.search(r"glass|lens|visor", mat_lower))
    is_hair_name = bool(re.search(r"hair|beard|eyelash|eyebrow|lash|brow", mat_lower)) and not bool(
        re.search(r"cap|hat|helmet", mat_lower)
    )
    is_skin_or_organic = bool(
        re.search(r"head|skin|face|teeth|eyeball|eye|hair|beard|eyelash|eyebrow|lash|brow", mat_lower)
    )

    # Determine transparency mode
    # Safeguard 1 (Hair/Beard _HSR.Color vs _HSR.Alpha bug):
    # If a hair/beard/eyelash material has an _HSR image whose Alpha channel is a real 0..1 mask
    # (p90 >= 0.70, min < 0.10) while the Blender node graph produced weak alpha (p90 < 0.65, e.g.
    # accidentally wiring _HSR.Color RGB instead of _HSR.Alpha), override with true _HSR.Alpha!
    if is_hair_name:
        hsr_img = find_extra_image(mat, [r"_HSR(?:\.|$)"])
        if hsr_img is not None:
            hsr_raw = read_blender_image_rgba(hsr_img)
            if hsr_raw is not None:
                hsr_a = resize_rgba(hsr_raw[:, :, 3:4], dim, dim)[:, :, 0]
                if float(np.percentile(hsr_a, 90)) >= 0.70 and float(hsr_a.min()) < 0.10:
                    if float(np.percentile(alpha_arr, 90)) < 0.65:
                        print(f"    [FIX] {mat.name}: weak hair alpha overridden with true _HSR.Alpha")
                        alpha_arr = np.clip(np.power(np.clip(hsr_a, 0.0, 1.0), 0.85), 0.0, 1.0)
                        a_min, a_max, a_mean, a_std = (
                            float(alpha_arr.min()),
                            float(alpha_arr.max()),
                            float(alpha_arr.mean()),
                            float(alpha_arr.std()),
                        )

    # Safeguard 2: Only treat Glass as translucent if it is an actual lens (Transmission > 0.1 or alpha < 0.92),
    # never an opaque glasses frame!
    mode = "opaque"
    if (is_glass_name and (trans > 0.1 or a_mean < 0.92)) or (trans > 0.35 and a_std < 0.05):
        mode = "translucent"
        if not bc_linked and trans > 0.3:
            bc_lin = np.full((dim, dim, 3), 0.008, dtype=np.float32)  # dark smoked charcoal tint
            alpha_arr = np.full((dim, dim), np.clip(a_mean if a_mean < 0.95 else 0.42, 0.25, 0.60), dtype=np.float32)
    elif a_min < 0.5 and a_max > 0.5 and a_std > 0.05:
        mode = "alphatest"
    elif is_hair_name and a_mean < 0.98:
        mode = "alphatest"

    # Lift pure [0,0,0] unlinked Beard/Eyebrow/Hair slightly, OR restore real _D hair strand texture
    # if a hair material was wired to a flat constant 1-stop ColorRamp while a rich _D image exists!
    bc_srgb = linear_to_srgb(np.clip(bc_lin, 0.0, 1.0))
    if is_hair_name and float(bc_srgb.std()) < 0.005:
        d_extra = find_extra_image(mat, [r"_D(?:\.|$)"])
        if d_extra is not None and not re.search(r"eyelash|lash|eyebrow|brow", mat_lower):
            d_raw = read_blender_image_rgba(d_extra)
            if d_raw is not None and float(d_raw[:, :, :3].std()) > 0.015:
                d_rs = resize_rgba(d_raw[:, :, :3], dim, dim)
                bc_srgb = np.clip(d_rs * 1.30 + 0.015, 0.0, 1.0)
                print(f"    [FIX] {mat.name}: flat hair ramp replaced with real _D strand diffuse")
    if not bc_linked and float(bc_srgb.max()) < 0.01:
        if "eyelash" in mat_lower or "lash" in mat_lower:
            bc_srgb = np.full((dim, dim, 3), 0.02, dtype=np.float32)
        elif is_hair_name:
            bc_srgb[:, :, 0] = 0.045
            bc_srgb[:, :, 1] = 0.038
            bc_srgb[:, :, 2] = 0.032

    # 3. Evaluate Metallic & Roughness (plus fallback to EXTRA_*_MAR / *_MA if unlinked)
    mar_extra = find_extra_image(mat, [r"_MAR\b", r"_MAR\.", r"_MA\b", r"_MA\."])
    mar_arr = resize_rgba(read_blender_image_rgba(mar_extra), dim, dim) if mar_extra else None

    if bsdf and "Metallic" in bsdf.inputs and bsdf.inputs["Metallic"].is_linked:
        met = np.clip(ev.eval_input(bsdf.inputs["Metallic"], want_rgb=False)[:, :, 0], 0.0, 1.0)
    elif mar_arr is not None and not is_skin_or_organic:
        met = np.clip(mar_arr[:, :, 0], 0.0, 1.0)
    else:
        met_dv = float(bsdf.inputs["Metallic"].default_value) if (bsdf and "Metallic" in bsdf.inputs) else 0.0
        met = np.full((dim, dim), met_dv, dtype=np.float32)

    if is_skin_or_organic:
        # Arena Breakout MA.R on Head/Skin is cavity/SSS, NOT metal
        met = np.zeros((dim, dim), dtype=np.float32)

    if bsdf and "Roughness" in bsdf.inputs and bsdf.inputs["Roughness"].is_linked:
        rough = np.clip(ev.eval_input(bsdf.inputs["Roughness"], want_rgb=False)[:, :, 0], 0.05, 1.0)
    elif mar_arr is not None:
        rough = np.clip(mar_arr[:, :, 2], 0.05, 1.0)
    else:
        r_dv = float(bsdf.inputs["Roughness"].default_value) if (bsdf and "Roughness" in bsdf.inputs) else 0.65
        if mode == "translucent":
            r_dv = min(r_dv, 0.12)
        rough = np.full((dim, dim), np.clip(r_dv, 0.05, 1.0), dtype=np.float32)

    # 4. Evaluate Normal Map (DirectX -Y down for Source Engine!)
    norm_img = None
    norm_is_dx = True  # Arena Breakout _N/_NR are DirectX BC5 (-Y down)
    if bsdf and "Normal" in bsdf.inputs and bsdf.inputs["Normal"].is_linked:
        imgs = trace_upstream_images(bsdf.inputs["Normal"])
        if imgs:
            norm_img, saw_inv = imgs[0][0].image, imgs[0][1]
            # If Blender graph has an Invert node on Green, the raw texture is ALREADY DirectX (-Y)!
            norm_is_dx = saw_inv or bool(re.search(r"_(?:N|NR)(?:\.|$)", norm_img.name, re.I))
    if norm_img is None:
        norm_img = find_extra_image(mat, [r"_NR(?:\.|$)", r"_N(?:\.|$)"])
        norm_is_dx = True

    if norm_img is not None:
        n_raw = read_blender_image_rgba(norm_img)
    else:
        n_raw = None

    if n_raw is not None:
        n_dim = nearest_pot(max(n_raw.shape[0], n_raw.shape[1]), lo=64, hi=1024)
        n_rs = resize_rgba(n_raw, n_dim, n_dim)
        nx = n_rs[:, :, 0] * 2.0 - 1.0
        ny_raw = n_rs[:, :, 1] * 2.0 - 1.0
        # Keep DirectX -Y as-is; invert only if raw texture was OpenGL (+Y)
        ny = ny_raw if norm_is_dx else -ny_raw
        nz = np.sqrt(np.maximum(0.0, 1.0 - np.clip(nx * nx + ny * ny, 0.0, 0.9999)))
        nlen = np.maximum(np.sqrt(nx * nx + ny * ny + nz * nz), 1e-6)
        nx, ny, nz = nx / nlen, ny / nlen, nz / nlen
        rough_n = resize_rgba(rough[:, :, None], n_dim, n_dim)[:, :, 0]
        met_n = resize_rgba(met[:, :, None], n_dim, n_dim)[:, :, 0]
    else:
        n_dim = 64
        nx = np.zeros((n_dim, n_dim), dtype=np.float32)
        ny = np.zeros((n_dim, n_dim), dtype=np.float32)
        nz = np.ones((n_dim, n_dim), dtype=np.float32)
        rough_n = resize_rgba(rough[:, :, None], n_dim, n_dim)[:, :, 0]
        met_n = resize_rgba(met[:, :, None], n_dim, n_dim)[:, :, 0]

    phong_mask = np.clip(((1.0 - rough_n) ** 1.6) * 0.85 + met_n * 0.35, 0.08, 1.0)
    norm_rgba = np.stack([nx * 0.5 + 0.5, ny * 0.5 + 0.5, nz * 0.5 + 0.5, phong_mask], axis=-1).astype(np.float32)

    # Exponent texture (R = gloss exponent, G = metallic tint, B = 0)
    e_dim = min(dim, 512)
    rough_e = resize_rgba(rough[:, :, None], e_dim, e_dim)[:, :, 0]
    met_e = resize_rgba(met[:, :, None], e_dim, e_dim)[:, :, 0]
    exp_r = np.clip(((1.0 - rough_e) ** 2.0) * 0.85 + 0.05, 0.05, 0.95)
    exp_g = np.clip(met_e * 0.80, 0.0, 1.0)
    exp_b = np.zeros_like(exp_r)
    exp_rgb = np.stack([exp_r, exp_g, exp_b], axis=-1).astype(np.float32)

    # Write TGAs & empty .txt sidecars
    os.makedirs(work_tex_dir, exist_ok=True)
    os.makedirs(out_mat_dir, exist_ok=True)

    d_tga = os.path.join(work_tex_dir, f"{short_name}_d.tga")
    n_tga = os.path.join(work_tex_dir, f"{short_name}_n.tga")
    e_tga = os.path.join(work_tex_dir, f"{short_name}_e.tga")

    if mode in ("alphatest", "translucent"):
        d_rgba = np.concatenate([bc_srgb, alpha_arr[:, :, None]], axis=2)
        write_tga_rgba(d_tga, d_rgba)
    else:
        write_tga_rgb(d_tga, bc_srgb)

    write_tga_rgba(n_tga, norm_rgba)
    write_tga_rgb(e_tga, exp_rgb)

    # Also save OpenGL normal PNG (with inverted G) for clean Blender rigged.blend EEVEE preview
    n_gl_rgba = np.stack([nx * 0.5 + 0.5, (-ny) * 0.5 + 0.5, nz * 0.5 + 0.5, np.ones_like(nx)], axis=-1).astype(
        np.float32
    )
    n_gl_tga = os.path.join(work_tex_dir, f"{short_name}_n_gl.tga")
    write_tga_rgba(n_gl_tga, n_gl_rgba)

    for tga in (d_tga, n_tga, e_tga):
        txt_sidecar = os.path.splitext(tga)[0] + ".txt"
        with open(txt_sidecar, "w", encoding="ascii") as f:
            f.write("")  # Empty sidecar — NEVER "normal" "1" on pre-baked normals!
        cmd = [vtex_exe, "-nopause", "-quiet", "-game", game_dir, "-outdir", out_mat_dir, tga]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"vtex failed for {tga}: {res.stdout}\n{res.stderr}")

    # Write VMT
    rel_base = f"models/{rel_subdir}/{short_name}"
    phong_boost = "2.2" if mode == "translucent" else ("0.85" if is_hair_name else "1.15")
    rim_boost = "0.20" if is_hair_name else "0.35"
    vmt_lines = [
        '"VertexLitGeneric"',
        "{",
        f'\t"$basetexture" "{rel_base}_d"',
        f'\t"$bumpmap" "{rel_base}_n"',
        f'\t"$phongexponenttexture" "{rel_base}_e"',
        '\t"$model" "1"',
        '\t"$halflambert" "1"',
        '\t"$phong" "1"',
        f'\t"$phongboost" "{phong_boost}"',
        '\t"$phongfresnelranges" "[0.15 0.5 1.0]"',
        '\t"$phongalbedotint" "1"',
        '\t"$rimlight" "1"',
        '\t"$rimlightexponent" "8"',
        f'\t"$rimlightboost" "{rim_boost}"',
    ]
    if mode == "alphatest":
        vmt_lines.extend(
            [
                '\t"$alphatest" "1"',
                '\t"$alphatestreference" "0.35"',
                '\t"$allowalphatocoverage" "1"',
                '\t"$nocull" "1"',
            ]
        )
    elif mode == "translucent":
        vmt_lines.extend(
            [
                '\t"$translucent" "1"',
                '\t"$nocull" "1"',
            ]
        )
    vmt_lines.append("}")
    vmt_path = os.path.join(out_mat_dir, f"{short_name}.vmt")
    with open(vmt_path, "w", encoding="ascii") as f:
        f.write("\n".join(vmt_lines) + "\n")

    print(
        f"  MAT {short_name:24s} <- {mat.name:44s} | {dim:4d}px | mode={mode:11s} | "
        f"a=[{a_min:.2f},{a_max:.2f}] rough={float(rough.mean()):.2f} met={float(met.mean()):.2f}"
    )
    return {
        "short_name": short_name,
        "orig_name": mat.name,
        "mode": mode,
        "d_tga": d_tga,
        "n_gl_tga": n_gl_tga,
        "rough_mean": float(rough.mean()),
        "met_mean": float(met.mean()),
    }


# ---------------------------------------------------------------------------
# UE4 -> ValveBiped 56-Bone Mapping
# ---------------------------------------------------------------------------
UE4_TO_VALVE_DIRECT = {
    "pelvis": "ValveBiped.Bip01_Pelvis",
    "spine_01": "ValveBiped.Bip01_Spine",
    "spine_02": "ValveBiped.Bip01_Spine1",
    "spine_03": "ValveBiped.Bip01_Spine2",
    "ribcage": "ValveBiped.Bip01_Spine4",
    "spine_04": "ValveBiped.Bip01_Spine4",
    "spine_05": "ValveBiped.Bip01_Spine4",
    "neck_01": "ValveBiped.Bip01_Neck1",
    "neck_02": "ValveBiped.Bip01_Neck1",
    "head": "ValveBiped.Bip01_Head1",
    "clavicle_l": "ValveBiped.Bip01_L_Clavicle",
    "clavicle_r": "ValveBiped.Bip01_R_Clavicle",
    "upperarm_l": "ValveBiped.Bip01_L_UpperArm",
    "upperarm_r": "ValveBiped.Bip01_R_UpperArm",
    "lowerarm_l": "ValveBiped.Bip01_L_Forearm",
    "lowerarm_r": "ValveBiped.Bip01_R_Forearm",
    "hand_l": "ValveBiped.Bip01_L_Hand",
    "hand_r": "ValveBiped.Bip01_R_Hand",
    "thigh_l": "ValveBiped.Bip01_L_Thigh",
    "thigh_r": "ValveBiped.Bip01_R_Thigh",
    "calf_l": "ValveBiped.Bip01_L_Calf",
    "calf_r": "ValveBiped.Bip01_R_Calf",
    "foot_l": "ValveBiped.Bip01_L_Foot",
    "foot_r": "ValveBiped.Bip01_R_Foot",
    "ball_l": "ValveBiped.Bip01_L_Toe0",
    "ball_r": "ValveBiped.Bip01_R_Toe0",
    # Left fingers
    "thumb_01_l": "ValveBiped.Bip01_L_Finger0",
    "thumb_02_l": "ValveBiped.Bip01_L_Finger01",
    "thumb_03_l": "ValveBiped.Bip01_L_Finger02",
    "index_01_l": "ValveBiped.Bip01_L_Finger1",
    "index_02_l": "ValveBiped.Bip01_L_Finger11",
    "index_03_l": "ValveBiped.Bip01_L_Finger12",
    "middle_01_l": "ValveBiped.Bip01_L_Finger2",
    "middle_02_l": "ValveBiped.Bip01_L_Finger21",
    "middle_03_l": "ValveBiped.Bip01_L_Finger22",
    "ring_01_l": "ValveBiped.Bip01_L_Finger3",
    "ring_02_l": "ValveBiped.Bip01_L_Finger31",
    "ring_03_l": "ValveBiped.Bip01_L_Finger32",
    "pinky_01_l": "ValveBiped.Bip01_L_Finger4",
    "pinky_02_l": "ValveBiped.Bip01_L_Finger41",
    "pinky_03_l": "ValveBiped.Bip01_L_Finger42",
    # Right fingers
    "thumb_01_r": "ValveBiped.Bip01_R_Finger0",
    "thumb_02_r": "ValveBiped.Bip01_R_Finger01",
    "thumb_03_r": "ValveBiped.Bip01_R_Finger02",
    "index_01_r": "ValveBiped.Bip01_R_Finger1",
    "index_02_r": "ValveBiped.Bip01_R_Finger11",
    "index_03_r": "ValveBiped.Bip01_R_Finger12",
    "middle_01_r": "ValveBiped.Bip01_R_Finger2",
    "middle_02_r": "ValveBiped.Bip01_R_Finger21",
    "middle_03_r": "ValveBiped.Bip01_R_Finger22",
    "ring_01_r": "ValveBiped.Bip01_R_Finger3",
    "ring_02_r": "ValveBiped.Bip01_R_Finger31",
    "ring_03_r": "ValveBiped.Bip01_R_Finger32",
    "pinky_01_r": "ValveBiped.Bip01_R_Finger4",
    "pinky_02_r": "ValveBiped.Bip01_R_Finger41",
    "pinky_03_r": "ValveBiped.Bip01_R_Finger42",
    # Known accessory roots
    "glasses_skeleton": "ValveBiped.Bip01_Head1",
    "hair_root": "ValveBiped.Bip01_Head1",
    "cloak_root": "ValveBiped.Bip01_Spine4",
}

UE4_PATTERNS = [
    (re.compile(r"^upperarm_(?:twist_\d+_|l_middleSlider)", re.I), None),
    (re.compile(r"^upperarm_.*_l$", re.I), "ValveBiped.Bip01_L_UpperArm"),
    (re.compile(r"^upperarm_.*_r$", re.I), "ValveBiped.Bip01_R_UpperArm"),
    (re.compile(r"^upperarm_l_", re.I), "ValveBiped.Bip01_L_UpperArm"),
    (re.compile(r"^upperarm_r_", re.I), "ValveBiped.Bip01_R_UpperArm"),
    (re.compile(r"^lowerarm_.*_l$", re.I), "ValveBiped.Bip01_L_Forearm"),
    (re.compile(r"^lowerarm_.*_r$", re.I), "ValveBiped.Bip01_R_Forearm"),
    (re.compile(r"^lowerarm_l_", re.I), "ValveBiped.Bip01_L_Forearm"),
    (re.compile(r"^lowerarm_r_", re.I), "ValveBiped.Bip01_R_Forearm"),
    (re.compile(r"^hand_l_", re.I), "ValveBiped.Bip01_L_Hand"),
    (re.compile(r"^hand_r_", re.I), "ValveBiped.Bip01_R_Hand"),
    (re.compile(r"^(?:item|fx_hand)_l", re.I), "ValveBiped.Bip01_L_Hand"),
    (re.compile(r"^(?:item|fx_hand)_r", re.I), "ValveBiped.Bip01_R_Hand"),
    (re.compile(r"^thigh_.*_l$", re.I), "ValveBiped.Bip01_L_Thigh"),
    (re.compile(r"^thigh_.*_r$", re.I), "ValveBiped.Bip01_R_Thigh"),
    (re.compile(r"^thigh_l_", re.I), "ValveBiped.Bip01_L_Thigh"),
    (re.compile(r"^thigh_r_", re.I), "ValveBiped.Bip01_R_Thigh"),
    (re.compile(r"^calf_.*_l$", re.I), "ValveBiped.Bip01_L_Calf"),
    (re.compile(r"^calf_.*_r$", re.I), "ValveBiped.Bip01_R_Calf"),
    (re.compile(r"^calf_l_", re.I), "ValveBiped.Bip01_L_Calf"),
    (re.compile(r"^calf_r_", re.I), "ValveBiped.Bip01_R_Calf"),
    (re.compile(r"^(?:FACIAL_|head|face|ear|eye|hair|beard|cap|hat|glass|mask|helmet|visor|jaw|tongue)", re.I), "ValveBiped.Bip01_Head1"),
    (re.compile(r"^upperchest_", re.I), "ValveBiped.Bip01_Spine4"),
    (re.compile(r"^collar_", re.I), "ValveBiped.Bip01_Spine4"),
    (re.compile(r"^chest_jnt", re.I), "ValveBiped.Bip01_Spine2"),
    (re.compile(r"^cloak_", re.I), "ValveBiped.Bip01_Spine4"),
]


def map_ue4_vg_to_valve(vg_name, bone_parent_map, fallback_log):
    """Map any UE4 vertex group name to one of the 56 ValveBiped bones."""
    low = vg_name.lower()
    if low in UE4_TO_VALVE_DIRECT:
        return UE4_TO_VALVE_DIRECT[low]
    for pat, target in UE4_PATTERNS:
        if target and pat.search(vg_name):
            return target

    # Walk parent chain in merged UE4 armature hierarchy (handles Cloak_*, Hair_*, Physics_Dog_Jnt_*, pendant_Jnt*, etc.)
    cur = vg_name
    seen = set()
    while cur and cur not in seen:
        seen.add(cur)
        par = bone_parent_map.get(cur)
        if not par:
            break
        plow = par.lower()
        if plow in UE4_TO_VALVE_DIRECT:
            mapped = UE4_TO_VALVE_DIRECT[plow]
            fallback_log[vg_name] = f"{mapped} (via parent {par})"
            return mapped
        for pat, target in UE4_PATTERNS:
            if target and pat.search(par):
                fallback_log[vg_name] = f"{target} (via parent {par})"
                return target
        cur = par

    return None


# ---------------------------------------------------------------------------
# Skeleton Math: Valve FK, M_mesh, Zero-Rotation-Delta M_valve_custom
# ---------------------------------------------------------------------------
def compute_valve_fk(bones_list):
    """Compute world 4x4 matrices, world pos, world rot3, local pos, local rot3 for Valve skeleton."""
    world_M = {}
    v_pos = {}
    v_rot = {}
    t_std = {}
    rot_std = {}
    rot_xyz_std = {}
    parent_map = {}
    name_to_idx = {}
    for b in bones_list:
        nm = b["name"]
        idx = b["idx"]
        p_idx = b["parent"]
        name_to_idx[nm] = idx
        parent_map[nm] = bones_list[p_idx]["name"] if p_idx >= 0 else None
        pos = Vector(b["pos"])
        eul = Euler(b["rot_xyz"], "XYZ")
        rmat = eul.to_matrix()
        T = Matrix.Translation(pos) @ rmat.to_4x4()
        M = (world_M[bones_list[p_idx]["name"]] @ T) if p_idx >= 0 else T
        world_M[nm] = M
        v_pos[nm] = M.translation.copy()
        v_rot[nm] = M.to_3x3()
        t_std[nm] = pos.copy()
        rot_std[nm] = rmat.copy()
        rot_xyz_std[nm] = tuple(b["rot_xyz"])
    return {
        "bones": bones_list,
        "world_M": world_M,
        "v_pos": v_pos,
        "v_rot": v_rot,
        "t_std": t_std,
        "rot_std": rot_std,
        "rot_xyz_std": rot_xyz_std,
        "parent": parent_map,
        "name_to_idx": name_to_idx,
    }


def shortest_arc_rot(v_rot_mat, target_dir):
    """Shortest-arc swing rotating Valve bone's +X axis to target_dir with zero twist."""
    if target_dir.length < 1e-6:
        return v_rot_mat.copy()
    v_x = (v_rot_mat @ Vector((1.0, 0.0, 0.0))).normalized()
    t_dir = target_dir.normalized()
    q = v_x.rotation_difference(t_dir)
    return q.to_matrix() @ v_rot_mat


def ortho_basis(x_vec, y_hint):
    """Build right-handed orthonormal 3x3 basis with col0 = x_vec, col1 aligned toward y_hint."""
    x = x_vec.normalized()
    y = y_hint - x * y_hint.dot(x)
    if y.length < 1e-6:
        y = Vector((0.0, 1.0, 0.0)) if abs(x.y) < 0.9 else Vector((1.0, 0.0, 0.0))
        y = (y - x * y.dot(x)).normalized()
    else:
        y = y.normalized()
    z = x.cross(y).normalized()
    y = z.cross(x).normalized()
    # Columns x, y, z
    return Matrix(((x.x, y.x, z.x), (x.y, y.y, z.y), (x.z, y.z, z.z)))


def build_mesh_and_custom_rigs(ue_heads_hu, vfk):
    """Construct exact M_mesh and Zero-Rotation-Delta M_valve_custom from UE4 joint heads (in HU).

    Returns (m_pos, m_rot, t_custom, c_world_M).
    """
    v_pos = vfk["v_pos"]
    v_rot = vfk["v_rot"]
    t_std = vfk["t_std"]
    rot_std = vfk["rot_std"]
    parent_map = vfk["parent"]
    bones = vfk["bones"]

    # 1. Extract M_mesh world positions for all 56 ValveBiped bones
    valve_to_ue = {v: k for k, v in UE4_TO_VALVE_DIRECT.items() if k in ue_heads_hu}
    # Ensure canonical primary UE4 bone names win
    primary_map = {
        "ValveBiped.Bip01_Pelvis": "pelvis",
        "ValveBiped.Bip01_Spine": "spine_01",
        "ValveBiped.Bip01_Spine1": "spine_02",
        "ValveBiped.Bip01_Spine2": "spine_03",
        "ValveBiped.Bip01_Neck1": "neck_01",
        "ValveBiped.Bip01_Head1": "head",
        "ValveBiped.Bip01_L_Clavicle": "clavicle_l",
        "ValveBiped.Bip01_R_Clavicle": "clavicle_r",
        "ValveBiped.Bip01_L_UpperArm": "upperarm_l",
        "ValveBiped.Bip01_R_UpperArm": "upperarm_r",
        "ValveBiped.Bip01_L_Forearm": "lowerarm_l",
        "ValveBiped.Bip01_R_Forearm": "lowerarm_r",
        "ValveBiped.Bip01_L_Hand": "hand_l",
        "ValveBiped.Bip01_R_Hand": "hand_r",
        "ValveBiped.Bip01_L_Thigh": "thigh_l",
        "ValveBiped.Bip01_R_Thigh": "thigh_r",
        "ValveBiped.Bip01_L_Calf": "calf_l",
        "ValveBiped.Bip01_R_Calf": "calf_r",
        "ValveBiped.Bip01_L_Foot": "foot_l",
        "ValveBiped.Bip01_R_Foot": "foot_r",
        "ValveBiped.Bip01_L_Toe0": "ball_l",
        "ValveBiped.Bip01_R_Toe0": "ball_r",
    }
    for side_u, side_v in (("l", "L"), ("r", "R")):
        for f_ue, f_idx in (("thumb", 0), ("index", 1), ("middle", 2), ("ring", 3), ("pinky", 4)):
            primary_map[f"ValveBiped.Bip01_{side_v}_Finger{f_idx}"] = f"{f_ue}_01_{side_u}"
            primary_map[f"ValveBiped.Bip01_{side_v}_Finger{f_idx}1"] = f"{f_ue}_02_{side_u}"
            primary_map[f"ValveBiped.Bip01_{side_v}_Finger{f_idx}2"] = f"{f_ue}_03_{side_u}"

    m_pos = {}
    for b in bones:
        nm = b["name"]
        if nm in primary_map and primary_map[nm] in ue_heads_hu:
            m_pos[nm] = ue_heads_hu[primary_map[nm]].copy()
        elif nm in valve_to_ue:
            m_pos[nm] = ue_heads_hu[valve_to_ue[nm]].copy()

    # Smooth Spine4 placement along Spine2 -> Neck1 line (UE4 ribcage is shifted far forward -Y!)
    sp2 = m_pos["ValveBiped.Bip01_Spine2"]
    nk1 = m_pos["ValveBiped.Bip01_Neck1"]
    if "ribcage" in ue_heads_hu:
        z_frac = np.clip((ue_heads_hu["ribcage"].z - sp2.z) / max(nk1.z - sp2.z, 1e-4), 0.45, 0.80)
    else:
        z_frac = 0.65
    m_pos["ValveBiped.Bip01_Spine4"] = sp2.lerp(nk1, float(z_frac))

    # 2. Compute M_mesh orientations (shortest-arc + palm-roll lock + flat-foot lock)
    m_rot = {}
    m_rot["ValveBiped.Bip01_Pelvis"] = v_rot["ValveBiped.Bip01_Pelvis"].copy()

    # Spine chain (gentle shortest-arc along spine curve)
    spine_chain = [
        ("ValveBiped.Bip01_Spine", "ValveBiped.Bip01_Spine1"),
        ("ValveBiped.Bip01_Spine1", "ValveBiped.Bip01_Spine2"),
        ("ValveBiped.Bip01_Spine2", "ValveBiped.Bip01_Spine4"),
        ("ValveBiped.Bip01_Spine4", "ValveBiped.Bip01_Neck1"),
        ("ValveBiped.Bip01_Neck1", "ValveBiped.Bip01_Head1"),
    ]
    for bnm, cnm in spine_chain:
        m_rot[bnm] = shortest_arc_rot(v_rot[bnm], m_pos[cnm] - m_pos[bnm])
    # Keep Head1 upright to match Valve head orientation cleanly (no forward/back head tilt!)
    m_rot["ValveBiped.Bip01_Head1"] = v_rot["ValveBiped.Bip01_Head1"].copy()

    # Legs (flat-foot lock on Foot & Toe0 so boots stay 100% flat at Z=0!)
    for side in ("L", "R"):
        th = f"ValveBiped.Bip01_{side}_Thigh"
        ca = f"ValveBiped.Bip01_{side}_Calf"
        ft = f"ValveBiped.Bip01_{side}_Foot"
        to = f"ValveBiped.Bip01_{side}_Toe0"
        m_rot[th] = shortest_arc_rot(v_rot[th], m_pos[ca] - m_pos[th])
        m_rot[ca] = shortest_arc_rot(v_rot[ca], m_pos[ft] - m_pos[ca])
        # Compute pure horizontal yaw difference between mesh foot direction and Valve foot direction
        v_fdir = Vector((v_pos[to].x - v_pos[ft].x, v_pos[to].y - v_pos[ft].y, 0.0))
        m_fdir = Vector((m_pos[to].x - m_pos[ft].x, m_pos[to].y - m_pos[ft].y, 0.0))
        dyaw = 0.0
        if v_fdir.length > 1e-4 and m_fdir.length > 1e-4:
            v_yaw = math.atan2(v_fdir.y, v_fdir.x)
            m_yaw = math.atan2(m_fdir.y, m_fdir.x)
            dyaw = m_yaw - v_yaw
            while dyaw > math.pi:
                dyaw -= 2 * math.pi
            while dyaw < -math.pi:
                dyaw += 2 * math.pi
        Rz = Matrix.Rotation(dyaw, 3, "Z")
        m_rot[ft] = Rz @ v_rot[ft]
        m_rot[to] = Rz @ v_rot[to]

    # Arms + Exact Palm-Roll Hand Basis + 30 Fingers
    for side in ("L", "R"):
        cl = f"ValveBiped.Bip01_{side}_Clavicle"
        ua = f"ValveBiped.Bip01_{side}_UpperArm"
        fa = f"ValveBiped.Bip01_{side}_Forearm"
        ha = f"ValveBiped.Bip01_{side}_Hand"
        m_rot[cl] = shortest_arc_rot(v_rot[cl], m_pos[ua] - m_pos[cl])
        m_rot[ua] = shortest_arc_rot(v_rot[ua], m_pos[fa] - m_pos[ua])
        m_rot[fa] = shortest_arc_rot(v_rot[fa], m_pos[ha] - m_pos[fa])

        f1 = f"ValveBiped.Bip01_{side}_Finger1"  # Index
        f2 = f"ValveBiped.Bip01_{side}_Finger2"  # Middle
        f4 = f"ValveBiped.Bip01_{side}_Finger4"  # Pinky
        B_v = ortho_basis(v_pos[f2] - v_pos[ha], v_pos[f1] - v_pos[f4])
        B_m = ortho_basis(m_pos[f2] - m_pos[ha], m_pos[f1] - m_pos[f4])
        m_rot[ha] = (B_m @ B_v.transposed()) @ v_rot[ha]

        # Fingers inherit hand palm roll, then shortest-arc swing along each phalanx
        for fi in range(5):
            b0 = f"ValveBiped.Bip01_{side}_Finger{fi}"
            b1 = f"ValveBiped.Bip01_{side}_Finger{fi}1"
            b2 = f"ValveBiped.Bip01_{side}_Finger{fi}2"
            r0_init = m_rot[ha] @ v_rot[ha].transposed() @ v_rot[b0]
            m_rot[b0] = shortest_arc_rot(r0_init, m_pos[b1] - m_pos[b0])
            r1_init = m_rot[b0] @ v_rot[b0].transposed() @ v_rot[b1]
            m_rot[b1] = shortest_arc_rot(r1_init, m_pos[b2] - m_pos[b1])
            m_rot[b2] = m_rot[b1] @ v_rot[b1].transposed() @ v_rot[b2]

    # Helper/attachment bones (forward, Anim_Attachment_RH/LH)
    for b in bones:
        nm = b["name"]
        if nm not in m_pos:
            pnm = parent_map[nm]
            m_pos[nm] = m_pos[pnm] + m_rot[pnm] @ t_std[nm]
            m_rot[nm] = m_rot[pnm] @ rot_std[nm]

    # 3. Construct Zero-Rotation-Delta M_valve_custom (100% exact rot_std, custom t_custom!)
    # Chain bones where local offset is along +X (bone length)
    chain_bones = {
        "ValveBiped.Bip01_Spine1",
        "ValveBiped.Bip01_Spine2",
        "ValveBiped.Bip01_Spine4",
        "ValveBiped.Bip01_Neck1",
        "ValveBiped.Bip01_Head1",
        "ValveBiped.Bip01_L_UpperArm",
        "ValveBiped.Bip01_R_UpperArm",
        "ValveBiped.Bip01_L_Forearm",
        "ValveBiped.Bip01_R_Forearm",
        "ValveBiped.Bip01_L_Hand",
        "ValveBiped.Bip01_R_Hand",
        "ValveBiped.Bip01_L_Calf",
        "ValveBiped.Bip01_R_Calf",
        "ValveBiped.Bip01_L_Foot",
        "ValveBiped.Bip01_R_Foot",
        "ValveBiped.Bip01_L_Toe0",
        "ValveBiped.Bip01_R_Toe0",
    }
    for side in ("L", "R"):
        for fi in range(5):
            chain_bones.add(f"ValveBiped.Bip01_{side}_Finger{fi}1")
            chain_bones.add(f"ValveBiped.Bip01_{side}_Finger{fi}2")

    helper_bones = {
        "ValveBiped.forward",
        "ValveBiped.Anim_Attachment_RH",
        "ValveBiped.Anim_Attachment_LH",
    }

    t_custom = {}
    for b in bones:
        nm = b["name"]
        pnm = parent_map[nm]
        if pnm is None:
            t_custom[nm] = m_pos[nm].copy()
        elif nm in helper_bones:
            if "Anim_Attachment" in nm:
                side = "R" if nm.endswith("_RH") else "L"
                ha = f"ValveBiped.Bip01_{side}_Hand"
                f2 = f"ValveBiped.Bip01_{side}_Finger2"
                ratio = (m_pos[f2] - m_pos[ha]).length / max((v_pos[f2] - v_pos[ha]).length, 1e-4)
                t_custom[nm] = t_std[nm] * float(np.clip(ratio, 0.80, 1.25))
            else:
                t_custom[nm] = t_std[nm].copy()
        elif nm in chain_bones:
            seg_len = (m_pos[nm] - m_pos[pnm]).length
            t_custom[nm] = Vector((seg_len, 0.0, 0.0))
        else:
            # Branching offset bone (Spine, Clavicle, Thigh, proximal Finger0..4)
            t_custom[nm] = m_rot[pnm].transposed() @ (m_pos[nm] - m_pos[pnm])

    # Forward kinematics for M_valve_custom
    def fk_custom(tc):
        cM = {}
        for b in bones:
            nm = b["name"]
            pnm = parent_map[nm]
            T = Matrix.Translation(tc[nm]) @ rot_std[nm].to_4x4()
            cM[nm] = (cM[pnm] @ T) if pnm is not None else T
        return cM

    c_world_M = fk_custom(t_custom)
    # Initial Pelvis Z & Y alignment so custom ankles match M_mesh ankles
    m_ankle = 0.5 * (m_pos["ValveBiped.Bip01_L_Foot"] + m_pos["ValveBiped.Bip01_R_Foot"])
    c_ankle = 0.5 * (
        c_world_M["ValveBiped.Bip01_L_Foot"].translation + c_world_M["ValveBiped.Bip01_R_Foot"].translation
    )
    t_custom["ValveBiped.Bip01_Pelvis"].z += m_ankle.z - c_ankle.z
    t_custom["ValveBiped.Bip01_Pelvis"].y += m_ankle.y - c_ankle.y
    c_world_M = fk_custom(t_custom)

    return m_pos, m_rot, t_custom, c_world_M


def compute_lbs_bake(verts_co, v_normals, v_weights, bone_names, m_pos, m_rot, c_world_M):
    """Deform vertices & normals via Linear Blend Skinning from M_mesh -> M_valve_custom."""
    n_bones = len(bone_names)
    skin_M = []
    skin_R = []
    for nm in bone_names:
        M_mesh = Matrix.Translation(m_pos[nm]) @ m_rot[nm].to_4x4()
        M_delta = c_world_M[nm] @ M_mesh.inverted()
        skin_M.append(M_delta)
        skin_R.append(M_delta.to_3x3())

    out_co = np.zeros((len(verts_co), 3), dtype=np.float32)
    out_no = np.zeros((len(verts_co), 3), dtype=np.float32)
    for vi in range(len(verts_co)):
        p = Vector(verts_co[vi])
        n = Vector(v_normals[vi])
        p_acc = Vector((0.0, 0.0, 0.0))
        n_acc = Vector((0.0, 0.0, 0.0))
        for bi, w in v_weights[vi]:
            p_acc += (skin_M[bi] @ p) * w
            n_acc += (skin_R[bi] @ n) * w
        if n_acc.length > 1e-6:
            n_acc.normalize()
        else:
            n_acc = Vector((0.0, -1.0, 0.0))
        out_co[vi] = (p_acc.x, p_acc.y, p_acc.z)
        out_no[vi] = (n_acc.x, n_acc.y, n_acc.z)
    return out_co, out_no


# ---------------------------------------------------------------------------
# Pure-Python SMD Writers
# ---------------------------------------------------------------------------
def write_nodes_and_skeleton(f, bones_list, t_map, rot_xyz_map):
    f.write("version 1\n")
    f.write("nodes\n")
    for b in bones_list:
        f.write(f'{b["idx"]} "{b["name"]}" {b["parent"]}\n')
    f.write("end\n")
    f.write("skeleton\n")
    f.write("time 0\n")
    for b in bones_list:
        nm = b["name"]
        p = t_map[nm]
        r = rot_xyz_map[nm]
        f.write(f'{b["idx"]} {p[0]:.6f} {p[1]:.6f} {p[2]:.6f} {r[0]:.6f} {r[1]:.6f} {r[2]:.6f}\n')
    f.write("end\n")


def write_anim_smd(path, bones_list, t_map, rot_xyz_map):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="ascii") as f:
        write_nodes_and_skeleton(f, bones_list, t_map, rot_xyz_map)


def write_mesh_smd(path, bones_list, t_map, rot_xyz_map, tris_data, verts_co, verts_no, v_weights):
    """Write reference or c_arms SMD.

    tris_data: list of (mat_name, (v0, v1, v2), (uv0, uv1, uv2))
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = ["version 1\n", "nodes\n"]
    for b in bones_list:
        lines.append(f'{b["idx"]} "{b["name"]}" {b["parent"]}\n')
    lines.append("end\nskeleton\ntime 0\n")
    for b in bones_list:
        nm = b["name"]
        p = t_map[nm]
        r = rot_xyz_map[nm]
        lines.append(f'{b["idx"]} {p[0]:.6f} {p[1]:.6f} {p[2]:.6f} {r[0]:.6f} {r[1]:.6f} {r[2]:.6f}\n')
    lines.append("end\ntriangles\n")

    for mat_nm, (v0, v1, v2), (uv0, uv1, uv2) in tris_data:
        lines.append(f"{mat_nm}\n")
        for vi, uv in ((v0, uv0), (v1, uv1), (v2, uv2)):
            co = verts_co[vi]
            no = verts_no[vi]
            ws = v_weights[vi]
            parent_b = ws[0][0]
            w_str = " ".join(f"{bi} {w:.6f}" for bi, w in ws)
            lines.append(
                f"{parent_b} {co[0]:.6f} {co[1]:.6f} {co[2]:.6f} "
                f"{no[0]:.6f} {no[1]:.6f} {no[2]:.6f} {uv[0]:.6f} {uv[1]:.6f} {len(ws)} {w_str}\n"
            )
    lines.append("end\n")
    with open(path, "w", encoding="ascii") as f:
        f.writelines(lines)


# ---------------------------------------------------------------------------
# 15-Solid Convex Ragdoll Physics & 17 Tight Hitboxes
# ---------------------------------------------------------------------------
RAGDOLL_BONES = [
    "ValveBiped.Bip01_Pelvis",
    "ValveBiped.Bip01_Spine2",
    "ValveBiped.Bip01_R_UpperArm",
    "ValveBiped.Bip01_L_UpperArm",
    "ValveBiped.Bip01_L_Forearm",
    "ValveBiped.Bip01_L_Hand",
    "ValveBiped.Bip01_R_Forearm",
    "ValveBiped.Bip01_R_Hand",
    "ValveBiped.Bip01_R_Thigh",
    "ValveBiped.Bip01_R_Calf",
    "ValveBiped.Bip01_Head1",
    "ValveBiped.Bip01_L_Thigh",
    "ValveBiped.Bip01_L_Calf",
    "ValveBiped.Bip01_L_Foot",
    "ValveBiped.Bip01_R_Foot",
]

BONE_TO_RAGDOLL = {
    "ValveBiped.Bip01_Pelvis": "ValveBiped.Bip01_Pelvis",
    "ValveBiped.Bip01_Spine": "ValveBiped.Bip01_Pelvis",
    "ValveBiped.Bip01_Spine1": "ValveBiped.Bip01_Pelvis",
    "ValveBiped.Bip01_Spine2": "ValveBiped.Bip01_Spine2",
    "ValveBiped.Bip01_Spine4": "ValveBiped.Bip01_Spine2",
    "ValveBiped.Bip01_L_Clavicle": "ValveBiped.Bip01_Spine2",
    "ValveBiped.Bip01_R_Clavicle": "ValveBiped.Bip01_Spine2",
    "ValveBiped.Bip01_Neck1": "ValveBiped.Bip01_Head1",
    "ValveBiped.Bip01_Head1": "ValveBiped.Bip01_Head1",
    "ValveBiped.forward": "ValveBiped.Bip01_Head1",
    "ValveBiped.Bip01_L_UpperArm": "ValveBiped.Bip01_L_UpperArm",
    "ValveBiped.Bip01_R_UpperArm": "ValveBiped.Bip01_R_UpperArm",
    "ValveBiped.Bip01_L_Forearm": "ValveBiped.Bip01_L_Forearm",
    "ValveBiped.Bip01_R_Forearm": "ValveBiped.Bip01_R_Forearm",
    "ValveBiped.Bip01_L_Hand": "ValveBiped.Bip01_L_Hand",
    "ValveBiped.Bip01_R_Hand": "ValveBiped.Bip01_R_Hand",
    "ValveBiped.Anim_Attachment_LH": "ValveBiped.Bip01_L_Hand",
    "ValveBiped.Anim_Attachment_RH": "ValveBiped.Bip01_R_Hand",
    "ValveBiped.Bip01_L_Thigh": "ValveBiped.Bip01_L_Thigh",
    "ValveBiped.Bip01_R_Thigh": "ValveBiped.Bip01_R_Thigh",
    "ValveBiped.Bip01_L_Calf": "ValveBiped.Bip01_L_Calf",
    "ValveBiped.Bip01_R_Calf": "ValveBiped.Bip01_R_Calf",
    "ValveBiped.Bip01_L_Foot": "ValveBiped.Bip01_L_Foot",
    "ValveBiped.Bip01_R_Foot": "ValveBiped.Bip01_R_Foot",
    "ValveBiped.Bip01_L_Toe0": "ValveBiped.Bip01_L_Foot",
    "ValveBiped.Bip01_R_Toe0": "ValveBiped.Bip01_R_Foot",
}
for _side in ("L", "R"):
    for _fi in range(5):
        BONE_TO_RAGDOLL[f"ValveBiped.Bip01_{_side}_Finger{_fi}"] = f"ValveBiped.Bip01_{_side}_Hand"
        BONE_TO_RAGDOLL[f"ValveBiped.Bip01_{_side}_Finger{_fi}1"] = f"ValveBiped.Bip01_{_side}_Hand"
        BONE_TO_RAGDOLL[f"ValveBiped.Bip01_{_side}_Finger{_fi}2"] = f"ValveBiped.Bip01_{_side}_Hand"

# Exact Valve 14 joint constraints & 13 collision pairs from female_01_phy_clean.txt
VALVE_RAGDOLL_CONSTRAINTS = [
    ("ValveBiped.Bip01_Spine2", (-48, 48), (-25, 25), (-25, 50)),
    ("ValveBiped.Bip01_R_UpperArm", (-39, 39), (-79, 95), (-93, 23)),
    ("ValveBiped.Bip01_L_UpperArm", (-30, 30), (-95, 84), (-86, 26)),
    ("ValveBiped.Bip01_L_Forearm", (0, 0), (0, 0), (-149, 4)),
    ("ValveBiped.Bip01_L_Hand", (-37, 37), (0, 0), (-57, 59)),
    ("ValveBiped.Bip01_R_Forearm", (0, 0), (0, 0), (-149, 4)),
    ("ValveBiped.Bip01_R_Hand", (-60, 60), (0, 0), (-57, 70)),
    ("ValveBiped.Bip01_R_Thigh", (-12, 12), (-8, 75), (-97, 32)),
    ("ValveBiped.Bip01_R_Calf", (0, 0), (0, 0), (-12, 126)),
    ("ValveBiped.Bip01_Head1", (-20, 20), (-25, 25), (-13, 30)),
    ("ValveBiped.Bip01_L_Thigh", (-12, 12), (-73, 6), (-93, 30)),
    ("ValveBiped.Bip01_L_Calf", (0, 0), (0, 0), (-8, 126)),
    ("ValveBiped.Bip01_L_Foot", (0, 0), (-19, 19), (-15, 35)),
    ("ValveBiped.Bip01_R_Foot", (0, 0), (-25, 6), (-15, 35)),
]

VALVE_COLLISION_PAIRS = [
    ("ValveBiped.Bip01_R_Forearm", "ValveBiped.Bip01_R_Thigh"),
    ("ValveBiped.Bip01_R_Forearm", "ValveBiped.Bip01_L_Thigh"),
    ("ValveBiped.Bip01_L_Forearm", "ValveBiped.Bip01_R_Thigh"),
    ("ValveBiped.Bip01_L_Forearm", "ValveBiped.Bip01_L_Thigh"),
    ("ValveBiped.Bip01_R_Foot", "ValveBiped.Bip01_L_Calf"),
    ("ValveBiped.Bip01_L_Foot", "ValveBiped.Bip01_R_Calf"),
    ("ValveBiped.Bip01_L_Foot", "ValveBiped.Bip01_R_Foot"),
    ("ValveBiped.Bip01_R_Calf", "ValveBiped.Bip01_L_Calf"),
    ("ValveBiped.Bip01_R_Thigh", "ValveBiped.Bip01_L_Thigh"),
    ("ValveBiped.Bip01_R_Forearm", "ValveBiped.Bip01_Spine2"),
    ("ValveBiped.Bip01_L_Forearm", "ValveBiped.Bip01_Spine2"),
    ("ValveBiped.Bip01_R_Forearm", "ValveBiped.Bip01_Pelvis"),
    ("ValveBiped.Bip01_L_Forearm", "ValveBiped.Bip01_Pelvis"),
]


def build_physics_smd(path, bones_list, t_map, rot_xyz_map, c_world_M, verts_co, v_weights):
    """Build 15 shrunk, simplified, 100% mathematically convex ragdoll hulls.

    Returns list of (bone_name, [(v0, v1, v2), ...]) for preview visualization.
    """
    bnames = [b["name"] for b in bones_list]
    name_to_idx = {b["name"]: b["idx"] for b in bones_list}
    clusters = {rb: [] for rb in RAGDOLL_BONES}
    for vi, ws in enumerate(v_weights):
        dom_bone = bnames[ws[0][0]]
        rb = BONE_TO_RAGDOLL.get(dom_bone, "ValveBiped.Bip01_Spine2")
        clusters[rb].append(verts_co[vi])

    lines = ["version 1\n", "nodes\n"]
    for b in bones_list:
        lines.append(f'{b["idx"]} "{b["name"]}" {b["parent"]}\n')
    lines.append("end\nskeleton\ntime 0\n")
    for b in bones_list:
        nm = b["name"]
        p = t_map[nm]
        r = rot_xyz_map[nm]
        lines.append(f'{b["idx"]} {p[0]:.6f} {p[1]:.6f} {p[2]:.6f} {r[0]:.6f} {r[1]:.6f} {r[2]:.6f}\n')
    lines.append("end\ntriangles\n")

    hull_meshes_out = []
    for rb in RAGDOLL_BONES:
        bidx = name_to_idx[rb]
        pts = np.array(clusters[rb], dtype=np.float32)
        if len(pts) < 12:
            # Fallback small box around bone origin
            o = c_world_M[rb].translation
            pts = np.array(
                [[o.x + dx, o.y + dy, o.z + dz] for dx in (-2, 2) for dy in (-2, 2) for dz in (-2, 2)],
                dtype=np.float32,
            )
        else:
            # Trim extreme 2% outliers per axis so straps/pouches/cloaks don't bloat ragdoll hull
            lo = np.percentile(pts, 2.5, axis=0)
            hi = np.percentile(pts, 97.5, axis=0)
            mask = np.all((pts >= lo) & (pts <= hi), axis=1)
            if mask.sum() >= 12:
                pts = pts[mask]

        centroid = pts.mean(axis=0)
        shrink = 0.86 if ("UpperArm" in rb or "Thigh" in rb or "Pelvis" in rb or "Spine2" in rb) else 0.90
        pts_s = centroid + (pts - centroid) * shrink

        # Build convex hull in bmesh, simplify to ~34 tris, re-convexify for guaranteed convexity!
        bm = bmesh.new()
        for p in pts_s:
            bm.verts.new((float(p[0]), float(p[1]), float(p[2])))
        bm.verts.ensure_lookup_table()
        bmesh.ops.convex_hull(bm, input=bm.verts)
        # Keep only hull faces' verts
        hull_pts = [v.co.copy() for v in bm.verts if len(v.link_faces) > 0]
        bm.free()

        # Subsample hull vertices to at most ~20 well-spread vertices (yields ~34-36 convex tris!)
        if len(hull_pts) > 20:
            # Farthest-point sampling guarantees clean low-poly convex hull with 100% convexity
            chosen = [hull_pts[0]]
            rem = hull_pts[1:]
            while len(chosen) < 20 and rem:
                best_i = max(range(len(rem)), key=lambda i: min((rem[i] - c).length_squared for c in chosen))
                chosen.append(rem.pop(best_i))
            hull_pts = chosen

        bm2 = bmesh.new()
        for p in hull_pts:
            bm2.verts.new(p)
        bm2.verts.ensure_lookup_table()
        bmesh.ops.convex_hull(bm2, input=bm2.verts)
        bmesh.ops.triangulate(bm2, faces=bm2.faces[:])
        bmesh.ops.recalc_face_normals(bm2, faces=bm2.faces[:])

        rb_tris = []
        for f in bm2.faces:
            if len(f.verts) != 3:
                continue
            no = f.normal
            vs = [v.co.copy() for v in f.verts]
            rb_tris.append(vs)
            lines.append("phys\n")
            for vco in vs:
                lines.append(
                    f"{bidx} {vco.x:.6f} {vco.y:.6f} {vco.z:.6f} "
                    f"{no.x:.6f} {no.y:.6f} {no.z:.6f} 0.000000 0.000000 1 {bidx} 1.000000\n"
                )
        bm2.free()
        hull_meshes_out.append((rb, rb_tris))

    lines.append("end\n")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="ascii") as f:
        f.writelines(lines)
    return hull_meshes_out


HITBOX_SPEC = [
    (1, "ValveBiped.Bip01_Head1"),
    (2, "ValveBiped.Bip01_Spine2"),
    (2, "ValveBiped.Bip01_Spine4"),
    (3, "ValveBiped.Bip01_Pelvis"),
    (3, "ValveBiped.Bip01_Spine"),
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
]


def write_hitboxes_qci(path, bones_list, c_world_M, verts_co, v_weights):
    """Write 17 tight bone-local $hbox hitboxes."""
    bnames = [b["name"] for b in bones_list]
    local_pts = collections.defaultdict(list)
    inv_M = {nm: c_world_M[nm].inverted() for _, nm in HITBOX_SPEC}

    for vi, ws in enumerate(v_weights):
        p = Vector(verts_co[vi])
        dom = bnames[ws[0][0]]
        # Fold fingers/toes/neck into their hitbox parent
        if "_Finger" in dom:
            dom = dom[: dom.index("_Finger")] + "_Hand"
        elif dom.endswith("_Toe0"):
            dom = dom.replace("_Toe0", "_Foot")
        elif dom == "ValveBiped.Bip01_Neck1":
            dom = "ValveBiped.Bip01_Head1"
        if dom in inv_M:
            lp = inv_M[dom] @ p
            local_pts[dom].append((lp.x, lp.y, lp.z))

    lines = ['$hboxset "default"\n']
    for hg, bnm in HITBOX_SPEC:
        pts = local_pts.get(bnm, [])
        if len(pts) >= 6:
            arr = np.array(pts, dtype=np.float32)
            bmin = np.percentile(arr, 1.5, axis=0)
            bmax = np.percentile(arr, 98.5, axis=0)
            # Ensure minimum thickness 1.0 HU
            for ax in range(3):
                if bmax[ax] - bmin[ax] < 1.0:
                    mid = 0.5 * (bmin[ax] + bmax[ax])
                    bmin[ax] = mid - 0.5
                    bmax[ax] = mid + 0.5
        else:
            bmin = (-2.0, -2.0, -2.0)
            bmax = (2.0, 2.0, 2.0)
        lines.append(
            f'$hbox {hg} "{bnm}" {bmin[0]:.3f} {bmin[1]:.3f} {bmin[2]:.3f} '
            f'{bmax[0]:.3f} {bmax[1]:.3f} {bmax[2]:.3f}\n'
        )
    with open(path, "w", encoding="ascii") as f:
        f.writelines(lines)


# ---------------------------------------------------------------------------
# First-Person C-Arms Fitting (43-Bone c_arms_citizen.mdl)
# ---------------------------------------------------------------------------
def build_c_arms_smd(
    path,
    carms_vfk,
    body_bone_names,
    m_pos,
    m_rot,
    orig_verts_co,
    orig_verts_no,
    orig_v_weights,
    tris_data,
):
    """Slice arm+glove+hand+finger faces and fit smoothly onto exact c_arms_citizen 43-bone skeleton."""
    arm_bones_set = set()
    for side in ("L", "R"):
        arm_bones_set.add(f"ValveBiped.Bip01_{side}_UpperArm")
        arm_bones_set.add(f"ValveBiped.Bip01_{side}_Forearm")
        arm_bones_set.add(f"ValveBiped.Bip01_{side}_Hand")
        for fi in range(5):
            arm_bones_set.add(f"ValveBiped.Bip01_{side}_Finger{fi}")
            arm_bones_set.add(f"ValveBiped.Bip01_{side}_Finger{fi}1")
            arm_bones_set.add(f"ValveBiped.Bip01_{side}_Finger{fi}2")

    carms_name_to_idx = carms_vfk["name_to_idx"]
    carms_v_pos = carms_vfk["v_pos"]
    carms_world_M = carms_vfk["world_M"]

    # Compute per-vertex arm weight sum
    v_arm_w = np.zeros(len(orig_verts_co), dtype=np.float32)
    for vi, ws in enumerate(orig_v_weights):
        s = 0.0
        for bi, w in ws:
            if body_bone_names[bi] in arm_bones_set:
                s += w
        v_arm_w[vi] = s

    # Select triangles whose 3 vertices are predominantly arm/hand (avg >= 0.55 and min >= 0.30)
    kept_tris = []
    used_verts = set()
    for mat_nm, (v0, v1, v2), uvs in tris_data:
        ws3 = (v_arm_w[v0], v_arm_w[v1], v_arm_w[v2])
        if (ws3[0] + ws3[1] + ws3[2]) / 3.0 >= 0.55 and min(ws3) >= 0.25:
            kept_tris.append((mat_nm, (v0, v1, v2), uvs))
            used_verts.update((v0, v1, v2))

    # Build segment-length-scaled transforms from M_mesh -> M_carms for every arm/hand/finger bone
    child_for_len = {}
    for side in ("L", "R"):
        child_for_len[f"ValveBiped.Bip01_{side}_UpperArm"] = f"ValveBiped.Bip01_{side}_Forearm"
        child_for_len[f"ValveBiped.Bip01_{side}_Forearm"] = f"ValveBiped.Bip01_{side}_Hand"
        child_for_len[f"ValveBiped.Bip01_{side}_Hand"] = f"ValveBiped.Bip01_{side}_Finger2"
        for fi in range(5):
            child_for_len[f"ValveBiped.Bip01_{side}_Finger{fi}"] = f"ValveBiped.Bip01_{side}_Finger{fi}1"
            child_for_len[f"ValveBiped.Bip01_{side}_Finger{fi}1"] = f"ValveBiped.Bip01_{side}_Finger{fi}2"

    carms_skin_M = {}
    carms_skin_R = {}
    for bnm in arm_bones_set:
        if bnm not in carms_world_M:
            continue
        M_mesh = Matrix.Translation(m_pos[bnm]) @ m_rot[bnm].to_4x4()
        sx = 1.0
        if bnm in child_for_len:
            cnm = child_for_len[bnm]
            l_m = (m_pos[cnm] - m_pos[bnm]).length
            l_c = (carms_v_pos[cnm] - carms_v_pos[bnm]).length
            if l_m > 1e-4:
                sx = float(np.clip(l_c / l_m, 0.78, 1.28))
        elif bnm.endswith("2") and "_Finger" in bnm:
            # Terminal phalanx inherits middle phalanx length ratio
            p_nm = bnm[:-1] + "1"
            if p_nm in child_for_len:
                l_m = (m_pos[bnm] - m_pos[p_nm]).length
                l_c = (carms_v_pos[bnm] - carms_v_pos[p_nm]).length
                if l_m > 1e-4:
                    sx = float(np.clip(l_c / l_m, 0.78, 1.28))
        syz = float(np.clip(math.sqrt(sx), 0.88, 1.12))
        S_local = Matrix.Diagonal((sx, syz, syz, 1.0))
        M_delta = carms_world_M[bnm] @ S_local @ M_mesh.inverted()
        carms_skin_M[bnm] = M_delta
        carms_skin_R[bnm] = (carms_world_M[bnm].to_3x3() @ m_rot[bnm].transposed())

    # Remap vertex indices compactly & deform
    old_to_new = {ovi: nvi for nvi, ovi in enumerate(sorted(used_verts))}
    c_co = np.zeros((len(old_to_new), 3), dtype=np.float32)
    c_no = np.zeros((len(old_to_new), 3), dtype=np.float32)
    c_weights = []

    for ovi, nvi in old_to_new.items():
        # Filter weights to arm bones only and renormalize
        aws = []
        for bi, w in orig_v_weights[ovi]:
            bnm = body_bone_names[bi]
            if bnm in carms_skin_M:
                aws.append((bnm, w))
        if not aws:
            # Fallback to nearest L/R UpperArm
            side = "L" if orig_verts_co[ovi][0] >= 0 else "R"
            aws = [(f"ValveBiped.Bip01_{side}_UpperArm", 1.0)]
        tot = sum(w for _, w in aws)
        aws = [(bnm, w / tot) for bnm, w in aws]

        p = Vector(orig_verts_co[ovi])
        n = Vector(orig_verts_no[ovi])
        p_acc = Vector((0.0, 0.0, 0.0))
        n_acc = Vector((0.0, 0.0, 0.0))
        for bnm, w in aws:
            p_acc += (carms_skin_M[bnm] @ p) * w
            n_acc += (carms_skin_R[bnm] @ n) * w
        if n_acc.length > 1e-6:
            n_acc.normalize()
        else:
            n_acc = Vector((0.0, -1.0, 0.0))
        c_co[nvi] = (p_acc.x, p_acc.y, p_acc.z)
        c_no[nvi] = (n_acc.x, n_acc.y, n_acc.z)
        c_weights.append([(carms_name_to_idx[bnm], w) for bnm, w in aws[:3]])

    remapped_tris = [
        (mat_nm, (old_to_new[v0], old_to_new[v1], old_to_new[v2]), uvs) for mat_nm, (v0, v1, v2), uvs in kept_tris
    ]
    write_mesh_smd(
        path,
        carms_vfk["bones"],
        carms_vfk["t_std"],
        carms_vfk["rot_xyz_std"],
        remapped_tris,
        c_co,
        c_no,
        c_weights,
    )
    print(f"  C-Arms SMD: {len(remapped_tris):,} tris, {len(old_to_new):,} verts")
    return c_co, remapped_tris


# ---------------------------------------------------------------------------
# QC Generation & StudioMDL Compilation
# ---------------------------------------------------------------------------
def build_common_body_qc_tail(rel_subdir, ref_anim_rel, prop_anim_rel, phys_smd, hitboxes_qci, include_models):
    lines = [
        '$surfaceprop "flesh"',
        '$contents "solid"',
        "$mostlyopaque",
        f'$cdmaterials "models/{rel_subdir}/"',
        "",
        '$attachment "eyes" "ValveBiped.Bip01_Head1" 4.2 -4.8 0 rotate 0 -80.1 -90',
        '$attachment "mouth" "ValveBiped.Bip01_Head1" 1.2 -5.8 0 rotate 0 -80 -90',
        '$attachment "chest" "ValveBiped.Bip01_Spine2" 5 4 0 rotate 0 90 90',
        '$attachment "forward" "ValveBiped.forward" 0 0 0 rotate 0 0 0',
        '$attachment "anim_attachment_RH" "ValveBiped.Anim_Attachment_RH" 0 0 0 rotate -90 -90 0',
        '$attachment "anim_attachment_LH" "ValveBiped.Anim_Attachment_LH" 0 0 0 rotate -90 -90 0',
        '$attachment "anim_attachment_head" "ValveBiped.Bip01_Head1" 0 0 0 rotate -90 -90 0',
        '$attachment "lefthand" "ValveBiped.Bip01_L_Hand" 0 0 0 rotate 0 0 0',
        '$attachment "zipline" "ValveBiped.Bip01_Spine4" 3 -4 0 rotate 0 0 0',
        '$attachment "beam_damage" "ValveBiped.Bip01_Spine2" 0 0 0 rotate 0 0 0',
        "",
        '$ikchain "rhand" "ValveBiped.Bip01_R_Hand" knee 0.707 0.707 0',
        '$ikchain "lhand" "ValveBiped.Bip01_L_Hand" knee 0.707 0.707 0',
        '$ikchain "rfoot" "ValveBiped.Bip01_R_Foot" knee 0.707 -0.707 0',
        '$ikchain "lfoot" "ValveBiped.Bip01_L_Foot" knee 0.707 -0.707 0',
        '$ikautoplaylock "rfoot" 1.0 0.1',
        '$ikautoplaylock "lfoot" 1.0 0.1',
        "",
        f'$include "{hitboxes_qci}"',
        "",
        f'$sequence "reference" "{ref_anim_rel}" fps 1',
        f'$animation "a_proportions" "{prop_anim_rel}" subtract "reference" 0',
        '$sequence "proportions" "a_proportions" predelta autoplay',
        f'$sequence "ragdoll" {{ "{prop_anim_rel}" activity "ACT_DIERAGDOLL" 1 fadein 0.2 fadeout 0.2 fps 30 }}',
        "",
    ]
    for inc in include_models:
        lines.append(f'$includemodel "{inc}"')
    lines.extend(
        [
            "",
            f'$collisionjoints "{phys_smd}"',
            "{",
            "\t$mass 70.0",
            "\t$inertia 10.00",
            "\t$damping 0.01",
            "\t$rotdamping 1.50",
            '\t$rootbone "valvebiped.bip01_pelvis"',
            '\t$jointmerge "ValveBiped.Bip01_Pelvis" "ValveBiped.Bip01_Spine1"',
            "\t$animatedfriction 1.000 400.000 0.500 0.300 0.000",
            "",
        ]
    )
    for bnm, (xn, xx), (yn, yx), (zn, zx) in VALVE_RAGDOLL_CONSTRAINTS:
        lines.append(f'\t$jointconstrain "{bnm}" x limit {xn:.2f} {xx:.2f} 0.00')
        lines.append(f'\t$jointconstrain "{bnm}" y limit {yn:.2f} {yx:.2f} 0.00')
        lines.append(f'\t$jointconstrain "{bnm}" z limit {zn:.2f} {zx:.2f} 0.00')
    lines.append("")
    for ba, bb in VALVE_COLLISION_PAIRS:
        lines.append(f'\t$jointcollide "{ba}" "{bb}"')
    lines.append("}\n")
    return "\n".join(lines)


def run_studiomdl(studiomdl_exe, game_dir, qc_path):
    cmd = [studiomdl_exe, "-game", game_dir, "-nop4", qc_path]
    res = subprocess.run(cmd, capture_output=True, text=True)
    out = (res.stdout or "") + "\n" + (res.stderr or "")
    if res.returncode != 0:
        raise RuntimeError(f"StudioMDL FAILED ({qc_path}):\n{out}")
    # Check for errors or bad convex hulls
    warns = [ln.strip() for ln in out.splitlines() if re.search(r"\b(ERROR|WARNING)\b", ln, re.I)]
    convex = [ln.strip() for ln in out.splitlines() if "convex elements" in ln.lower()]
    print(f"  Compiled {os.path.basename(qc_path)}: exit=0, warnings={len(warns)}, convex_lines={len(convex)}")
    for w in warns[:10]:
        print(f"    [StudioMDL WARN] {w}")
    for c in convex:
        if "1 convex elements" not in c.lower():
            print(f"    [CONVEX CHECK] {c}")
    return out


# ---------------------------------------------------------------------------
# Build Clean rigged.blend + Pose Stress Tests + C-Arms & Physics Previews
# ---------------------------------------------------------------------------
def build_rigged_blend_and_previews(
    work_dir,
    char_id,
    vfk,
    t_custom,
    c_world_M,
    baked_co,
    tris_data,
    v_weights,
    mat_infos,
    carms_co,
    carms_tris,
    hull_meshes,
    skip_previews=False,
):
    """Create a clean rigged.blend (1 merged multi-material mesh 'Body' + 56-bone ValveBiped armature)
    with evaluated TGA textures bound cleanly for EEVEE, then render 6 pose stress tests, C-Arms, and PHY hulls.
    """
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.app.handlers.depsgraph_update_post.clear()
    scene = bpy.context.scene

    # 1. Create clean Blender materials from compiled TGAs
    bl_mats = {}
    for mi in mat_infos:
        sn = mi["short_name"]
        m = bpy.data.materials.new(name=sn)
        if not m.use_nodes:
            m.use_nodes = True
        nt = m.node_tree
        nt.nodes.clear()
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

        d_img = bpy.data.images.load(mi["d_tga"], check_existing=False)
        d_img.colorspace_settings.name = "sRGB"
        d_img.pack()
        tex_d = nt.nodes.new("ShaderNodeTexImage")
        tex_d.image = d_img
        nt.links.new(tex_d.outputs["Color"], bsdf.inputs["Base Color"])

        if mi["mode"] in ("alphatest", "translucent"):
            nt.links.new(tex_d.outputs["Alpha"], bsdf.inputs["Alpha"])
            if hasattr(m, "blend_method"):
                m.blend_method = "CLIP" if mi["mode"] == "alphatest" else "BLEND"
            if hasattr(m, "alpha_threshold"):
                m.alpha_threshold = 0.35

        n_img = bpy.data.images.load(mi["n_gl_tga"], check_existing=False)
        n_img.colorspace_settings.name = "Non-Color"
        n_img.pack()
        tex_n = nt.nodes.new("ShaderNodeTexImage")
        tex_n.image = n_img
        nmap = nt.nodes.new("ShaderNodeNormalMap")
        nt.links.new(tex_n.outputs["Color"], nmap.inputs["Color"])
        nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

        bsdf.inputs["Roughness"].default_value = mi["rough_mean"]
        bsdf.inputs["Metallic"].default_value = mi["met_mean"]
        bl_mats[sn] = m

    # 2. Build merged single multi-material mesh 'Body'
    me = bpy.data.meshes.new("BodyMesh")
    mat_list = [mi["short_name"] for mi in mat_infos]
    mat_idx_map = {sn: i for i, sn in enumerate(mat_list)}
    for sn in mat_list:
        me.materials.append(bl_mats[sn])

    verts_list = [(float(p[0]), float(p[1]), float(p[2])) for p in baked_co]
    faces_list = [tri[1] for tri in tris_data]
    me.from_pydata(verts_list, [], faces_list)
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))

    uv_layer = me.uv_layers.new(name="UVMap")
    for fi, (mat_nm, _, uvs) in enumerate(tris_data):
        poly = me.polygons[fi]
        poly.material_index = mat_idx_map[mat_nm]
        for li, uv in zip(poly.loop_indices, uvs):
            uv_layer.data[li].uv = (float(uv[0]), float(uv[1]))
    me.update()

    body_obj = bpy.data.objects.new("Body", me)
    scene.collection.objects.link(body_obj)

    # 3. Create 56-bone ValveBiped Armature
    bones = vfk["bones"]
    parent_map = vfk["parent"]
    arm_data = bpy.data.armatures.new("ValveBipedArmature")
    arm_obj = bpy.data.objects.new("Armature", arm_data)
    scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    # Find children for clean bone visual lengths
    children = collections.defaultdict(list)
    for b in bones:
        p = parent_map[b["name"]]
        if p:
            children[p].append(b["name"])

    eb_map = {}
    for b in bones:
        nm = b["name"]
        eb = arm_data.edit_bones.new(nm)
        head = c_world_M[nm].translation.copy()
        x_dir = (c_world_M[nm].to_3x3() @ Vector((1.0, 0.0, 0.0))).normalized()
        # Tail along local +X axis so bone orientation matches ValveBiped axes cleanly
        blen = 2.0
        if children[nm]:
            dists = [(c_world_M[c].translation - head).length for c in children[nm]]
            blen = max(min(dists), 1.0)
        eb.head = head
        eb.tail = head + x_dir * blen
        eb_map[nm] = eb

    for b in bones:
        nm = b["name"]
        pnm = parent_map[nm]
        if pnm and pnm in eb_map:
            eb_map[nm].parent = eb_map[pnm]

    bpy.ops.object.mode_set(mode="OBJECT")

    # Assign vertex groups & Armature modifier
    for b in bones:
        body_obj.vertex_groups.new(name=b["name"])
    for vi, ws in enumerate(v_weights):
        for bi, w in ws:
            body_obj.vertex_groups[bi].add([vi], float(w), "REPLACE")

    body_obj.parent = arm_obj
    mod = body_obj.modifiers.new("Armature", "ARMATURE")
    mod.object = arm_obj

    rigged_path = os.path.join(work_dir, f"{char_id}_rigged.blend")
    bpy.ops.wm.save_as_mainfile(filepath=rigged_path)
    print(f"  Saved {rigged_path}")

    if skip_previews:
        return rigged_path

    # 4. Render 6 True-Axis Pose Stress Tests + C-Arms + Physics Overlay
    prev_dir = os.path.join(work_dir, "previews")
    os.makedirs(prev_dir, exist_ok=True)

    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 512
    scene.render.resolution_y = 640
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "Standard"

    scene.world = bpy.data.worlds.new("PrevWorld")
    if not scene.world.use_nodes:
        scene.world.use_nodes = True
    wnt = scene.world.node_tree
    wnt.nodes.clear()
    wbg = wnt.nodes.new("ShaderNodeBackground")
    wbg.inputs[0].default_value = (0.16, 0.18, 0.22, 1.0)
    wbg.inputs[1].default_value = 0.75
    wnt.links.new(wbg.outputs[0], wnt.nodes.new("ShaderNodeOutputWorld").inputs[0])

    # Scale-invariant SUN lights (avoids Blender 5.3 EEVEE high-wattage AREA-light artifacts at 70 HU)
    def add_sun(name, from_dir, energy, color=(1.0, 1.0, 1.0)):
        ld = bpy.data.lights.new(name, "SUN")
        ld.energy = energy
        ld.color = color
        ld.angle = math.radians(18.0)
        lo = bpy.data.objects.new(name, ld)
        scene.collection.objects.link(lo)
        lo.rotation_euler = (Vector((0.0, 0.0, 0.0)) - Vector(from_dir)).to_track_quat("-Z", "Y").to_euler()

    add_sun("Key", (0.7, -1.2, 0.9), 2.6, (1.0, 0.98, 0.95))
    add_sun("Fill", (-1.0, -0.8, 0.3), 1.1, (0.90, 0.95, 1.0))
    add_sun("Rim", (0.0, 1.2, 0.7), 1.4, (0.95, 0.98, 1.0))

    cam_d = bpy.data.cameras.new("PrevCam")
    cam_d.type = "ORTHO"
    cam_o = bpy.data.objects.new("PrevCam", cam_d)
    scene.collection.objects.link(cam_o)
    scene.camera = cam_o

    def set_cam(loc, tgt, oscl):
        cam_o.location = Vector(loc)
        cam_o.rotation_euler = (Vector(tgt) - cam_o.location).to_track_quat("-Z", "Y").to_euler()
        cam_d.ortho_scale = oscl

    def reset_pose():
        for pb in arm_obj.pose.bones:
            pb.rotation_mode = "QUATERNION"
            pb.rotation_quaternion = Quaternion((1, 0, 0, 0))
            pb.location = Vector((0, 0, 0))

    def rot_world_axis(bone_name, world_axis, deg):
        """Apply true world-axis rotation to a pose bone (independent of Valve local axis twists!)."""
        pb = arm_obj.pose.bones[bone_name]
        pb.rotation_mode = "QUATERNION"
        # Convert world axis into pose bone's rest-space local axis
        R_bone = pb.bone.matrix_local.to_3x3()
        local_ax = (R_bone.inverted() @ Vector(world_axis).normalized()).normalized()
        q_add = Quaternion(local_ax, math.radians(deg))
        pb.rotation_quaternion = pb.rotation_quaternion @ q_add

    # Pose 1: Valve Rest Front & Side
    reset_pose()
    bpy.context.view_layer.update()
    set_cam((0, -160, 35), (0, 0, 35), 78)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_01_rest_front.png")
    bpy.ops.render.render(write_still=True)

    set_cam((-160, 0, 35), (0, 0, 35), 78)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_02_rest_side.png")
    bpy.ops.render.render(write_still=True)

    # Pose 2: Arms Raised Overhead (checks armpit / shoulder / cloak / chest rig)
    reset_pose()
    rot_world_axis("ValveBiped.Bip01_L_UpperArm", (0, 1, 0), -110)
    rot_world_axis("ValveBiped.Bip01_R_UpperArm", (0, 1, 0), 110)
    rot_world_axis("ValveBiped.Bip01_L_Forearm", (0, 1, 0), -20)
    rot_world_axis("ValveBiped.Bip01_R_Forearm", (0, 1, 0), 20)
    bpy.context.view_layer.update()
    set_cam((0, -160, 44), (0, 0, 44), 92)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_03_arms_up.png")
    bpy.ops.render.render(write_still=True)

    # Pose 3: Forward Weapon Aim + Fist Curl + Head Turn (note: -X rotation swings -Z limbs FORWARD toward -Y!)
    reset_pose()
    rot_world_axis("ValveBiped.Bip01_R_UpperArm", (1, 0, 0), -68)
    rot_world_axis("ValveBiped.Bip01_R_UpperArm", (0, 0, 1), 22)
    rot_world_axis("ValveBiped.Bip01_R_Forearm", (0, 0, 1), 35)
    rot_world_axis("ValveBiped.Bip01_L_UpperArm", (1, 0, 0), -62)
    rot_world_axis("ValveBiped.Bip01_L_UpperArm", (0, 0, 1), -38)
    rot_world_axis("ValveBiped.Bip01_L_Forearm", (0, 0, 1), -45)
    rot_world_axis("ValveBiped.Bip01_Head1", (0, 0, 1), 25)
    # Curl right fingers into fist (along local Z of finger bones)
    for fi in range(1, 5):
        for suf, ang in (("", -65), ("1", -85), ("2", -65)):
            pb = arm_obj.pose.bones[f"ValveBiped.Bip01_R_Finger{fi}{suf}"]
            pb.rotation_mode = "QUATERNION"
            pb.rotation_quaternion = Quaternion((0, 0, 1), math.radians(ang))
    bpy.context.view_layer.update()
    set_cam((55, -145, 42), (0, -5, 42), 68)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_04_aim_fist.png")
    bpy.ops.render.render(write_still=True)

    # Pose 4: Deep Crouch (-X swings thighs forward, +X bends knees backward anatomically!)
    reset_pose()
    rot_world_axis("ValveBiped.Bip01_L_Thigh", (1, 0, 0), -85)
    rot_world_axis("ValveBiped.Bip01_R_Thigh", (1, 0, 0), -85)
    rot_world_axis("ValveBiped.Bip01_L_Calf", (1, 0, 0), 105)
    rot_world_axis("ValveBiped.Bip01_R_Calf", (1, 0, 0), 105)
    rot_world_axis("ValveBiped.Bip01_Spine1", (1, 0, 0), 18)
    bpy.context.view_layer.update()
    set_cam((-120, -110, 32), (0, 0, 32), 72)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_05_crouch.png")
    bpy.ops.render.render(write_still=True)

    # Pose 5: Running Stride
    reset_pose()
    rot_world_axis("ValveBiped.Bip01_L_Thigh", (1, 0, 0), -50)
    rot_world_axis("ValveBiped.Bip01_L_Calf", (1, 0, 0), 35)
    rot_world_axis("ValveBiped.Bip01_R_Thigh", (1, 0, 0), 38)
    rot_world_axis("ValveBiped.Bip01_R_Calf", (1, 0, 0), 65)
    rot_world_axis("ValveBiped.Bip01_R_UpperArm", (1, 0, 0), -45)
    rot_world_axis("ValveBiped.Bip01_L_UpperArm", (1, 0, 0), 35)
    bpy.context.view_layer.update()
    set_cam((-145, -70, 35), (0, 0, 35), 78)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_06_run.png")
    bpy.ops.render.render(write_still=True)

    # Pose 6: Physics Hulls Overlay (on Rest Pose)
    reset_pose()
    bpy.context.view_layer.update()
    body_obj.hide_render = True
    hull_mat = bpy.data.materials.new("PhysHullMat")
    if not hull_mat.use_nodes:
        hull_mat.use_nodes = True
    hnt = hull_mat.node_tree
    hnt.nodes.clear()
    hbsdf = hnt.nodes.new("ShaderNodeBsdfPrincipled")
    hbsdf.inputs["Base Color"].default_value = (0.15, 0.82, 0.42, 1.0)
    hbsdf.inputs["Roughness"].default_value = 0.45
    hnt.links.new(hbsdf.outputs["BSDF"], hnt.nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])

    hull_objs = []
    for rb, rtris in hull_meshes:
        hverts = []
        hfaces = []
        for tri in rtris:
            base = len(hverts)
            for v in tri:
                hverts.append((v.x, v.y, v.z))
            hfaces.append((base, base + 1, base + 2))
        hme = bpy.data.meshes.new(f"Hull_{rb}")
        hme.from_pydata(hverts, [], hfaces)
        hme.materials.append(hull_mat)
        ho = bpy.data.objects.new(f"Hull_{rb}", hme)
        scene.collection.objects.link(ho)
        hull_objs.append(ho)

    set_cam((45, -155, 35), (0, 0, 35), 78)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_07_physics_hulls.png")
    bpy.ops.render.render(write_still=True)
    for ho in hull_objs:
        bpy.data.objects.remove(ho, do_unlink=True)

    # Preview 8: C-Arms Preview
    cme = bpy.data.meshes.new("CArmsPrevMesh")
    for sn in mat_list:
        cme.materials.append(bl_mats[sn])
    cme.from_pydata(
        [(float(p[0]), float(p[1]), float(p[2])) for p in carms_co],
        [],
        [t[1] for t in carms_tris],
    )
    cme.polygons.foreach_set("use_smooth", [True] * len(cme.polygons))
    cuv = cme.uv_layers.new(name="UVMap")
    for fi, (mat_nm, _, uvs) in enumerate(carms_tris):
        poly = cme.polygons[fi]
        poly.material_index = mat_idx_map[mat_nm]
        for li, uv in zip(poly.loop_indices, uvs):
            cuv.data[li].uv = (float(uv[0]), float(uv[1]))
    cme.update()
    co_obj = bpy.data.objects.new("CArmsPrev", cme)
    scene.collection.objects.link(co_obj)
    set_cam((0, -90, -10), (0, 0, -10), 76)
    scene.render.filepath = os.path.join(prev_dir, f"{char_id}_08_c_arms.png")
    bpy.ops.render.render(write_still=True)

    print(f"  Rendered 8 preview images to {prev_dir}")
    return rigged_path


# ---------------------------------------------------------------------------
# Main Pipeline Orchestrator
# ---------------------------------------------------------------------------
def main():
    args = parse_args()
    char_id = args.char_id.lower()
    pack_id = args.pack_id.strip("/\\ ").lower()
    rel_subdir = f"{pack_id}/{char_id}" if pack_id else char_id
    npc_icon_id = f"{pack_id}_{char_id}" if pack_id else char_id

    work_dir = os.path.abspath(args.work_dir)
    os.makedirs(work_dir, exist_ok=True)

    bin_dir = args.bin_dir if args.bin_dir else os.path.join(os.path.dirname(os.path.abspath(args.game_dir)), "bin")
    vtex_exe = os.path.join(bin_dir, "vtex.exe")
    studiomdl_exe = os.path.join(bin_dir, "studiomdl.exe")
    icon_script = os.path.join(SCRIPT_DIR, "render_npc_icons.py")

    subdir_parts = [pack_id, char_id] if pack_id else [char_id]
    out_mat_dir = os.path.join(args.addon_dir, "materials", "models", *subdir_parts)
    out_mdl_dir = os.path.join(args.addon_dir, "models", *subdir_parts)
    staging_mdl_dir = os.path.join(args.game_dir, "models", *subdir_parts)
    entities_dir = os.path.join(args.addon_dir, "materials", "entities")

    print(f"==================================================================")
    print(f"UE4 RETARGET PIPELINE | id={rel_subdir} | gender={args.gender} | target_h={args.target_height} HU")
    print(f"  blend:    {args.blend}")
    print(f"  work_dir: {work_dir}")
    print(f"==================================================================")

    # Load or extract Valve reference skeletons directly from garrysmod_dir.vpk
    vrefs = load_or_extract_valve_refs(args.game_dir, args.valve_refs, work_dir)
    vfk_male = compute_valve_fk(vrefs["m_anm"]["bones"])
    vfk_female = compute_valve_fk(vrefs["f_anm"]["bones"])
    vfk_carms = compute_valve_fk(vrefs["c_arms_citizen"]["bones"])
    vfk_primary = vfk_female if args.gender == "female" else vfk_male

    # 1. Open source .blend
    bpy.app.handlers.depsgraph_update_post.clear()
    bpy.ops.wm.open_mainfile(filepath=args.blend)
    bpy.app.handlers.depsgraph_update_post.clear()

    # Reset all armatures to REST pose before reading bind geometry
    for o in bpy.data.objects:
        if o.type == "ARMATURE":
            o.data.pose_position = "REST"
    bpy.context.view_layer.update()

    # Filter visible meshes
    exclude_re = re.compile(args.exclude_meshes, re.I) if args.exclude_meshes else None
    kept_meshes = []
    for o in bpy.data.objects:
        if o.type != "MESH" or o.hide_viewport or o.hide_render:
            continue
        if len(o.data.polygons) == 0:
            continue
        if exclude_re and exclude_re.search(o.name):
            print(f"  [EXCLUDE regex] {o.name}")
            continue
        pts = [o.matrix_world @ v.co for v in o.data.vertices]
        cx = 0.5 * (min(p.x for p in pts) + max(p.x for p in pts))
        if args.x_cluster_target is not None:
            if abs(cx - args.x_cluster_target) > args.x_cluster_radius:
                print(f"  [EXCLUDE cluster cx={cx:.3f}] {o.name}")
                continue
        kept_meshes.append((o, cx))

    if not kept_meshes:
        raise RuntimeError("No visible meshes left after filtering!")

    median_x = float(np.median([cx for _, cx in kept_meshes]))
    print(f"Stage 1: Selected {len(kept_meshes)} meshes (median X = {median_x:.3f})")

    # 2. Pick best full humanoid armature in cluster & build merged bone parent map across ALL cluster armatures
    core_req = {"pelvis", "spine_01", "spine_03", "head", "upperarm_l", "hand_l", "thigh_l", "foot_l", "foot_r"}
    cluster_arms = []
    mesh_parent_arms = set()
    for o, _ in kept_meshes:
        if o.parent and o.parent.type == "ARMATURE":
            mesh_parent_arms.add(o.parent)
        for mod in o.modifiers:
            if mod.type == "ARMATURE" and mod.object:
                mesh_parent_arms.add(mod.object)

    for a in mesh_parent_arms:
        bset = {b.name.lower() for b in a.data.bones}
        has_core = core_req.issubset(bset)
        pel_x = (a.matrix_world @ a.data.bones["pelvis"].head_local).x if "pelvis" in a.data.bones else a.location.x
        cluster_arms.append((has_core, len(a.data.bones), -abs(pel_x - median_x), a))

    if not cluster_arms:
        raise RuntimeError("No armatures associated with selected meshes!")
    cluster_arms.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    main_arm = cluster_arms[0][3]
    print(f"  Main humanoid armature: {main_arm.name!r} ({len(main_arm.data.bones)} bones)")

    # Collect UE4 bone heads from main_arm first, then supplement from other cluster armatures
    ue_heads_world = {}
    bone_parent_map = {}
    ordered_arms = [t[3] for t in cluster_arms]
    for a in ordered_arms:
        mw = a.matrix_world
        for b in a.data.bones:
            if b.name not in bone_parent_map and b.parent is not None:
                bone_parent_map[b.name] = b.parent.name
            low = b.name.lower()
            if low not in ue_heads_world:
                ue_heads_world[low] = mw @ b.head_local

    # 3. Compute world bounding box, centering, & uniform scale to target_height HU
    all_pts = []
    for o, _ in kept_meshes:
        mw = o.matrix_world
        for v in o.data.vertices:
            all_pts.append(mw @ v.co)
    min_z = min(p.z for p in all_pts)
    max_z = max(p.z for p in all_pts)
    orig_h = max(max_z - min_z, 1e-4)
    scale = args.target_height / orig_h

    pelvis_x = ue_heads_world["pelvis"].x if "pelvis" in ue_heads_world else median_x
    ue_ankle_y = 0.5 * (ue_heads_world["foot_l"].y + ue_heads_world["foot_r"].y)
    valve_ankle_y = 0.5 * (
        vfk_primary["v_pos"]["ValveBiped.Bip01_L_Foot"].y + vfk_primary["v_pos"]["ValveBiped.Bip01_R_Foot"].y
    )

    # Verify facing direction (-Y forward, +X left)
    facing_y = ue_heads_world["ball_l"].y - ue_heads_world["foot_l"].y
    flip_180 = facing_y > 0.0
    if flip_180:
        print("  WARNING: Character faces +Y; auto-rotating 180 deg around Z to face -Y!")

    def xform_pt(p):
        dx = (p.x - pelvis_x) * scale
        dy = (p.y - ue_ankle_y) * scale
        dz = (p.z - min_z) * scale
        if flip_180:
            dx, dy = -dx, -dy
        return Vector((dx, dy + valve_ankle_y, dz))

    def xform_nrm(n):
        v = Vector((-n.x, -n.y, n.z)) if flip_180 else n.copy()
        return v.normalized() if v.length > 1e-6 else Vector((0.0, -1.0, 0.0))

    ue_heads_hu = {k: xform_pt(v) for k, v in ue_heads_world.items()}
    print(
        f"  Scale: {orig_h:.4f}m -> {args.target_height:.1f} HU (x{scale:.2f}), "
        f"head.z={ue_heads_hu['head'].z:.2f}, pelvis.z={ue_heads_hu['pelvis'].z:.2f}"
    )

    # 4. Stage 2: Deduplicate & Compile Materials -> Source VTF/VMT
    print("\nStage 2: Compiling Arena Breakout PBR -> Source VTF/VMT...")
    work_tex_dir = os.path.join(work_dir, "textures_tga")
    used_mats = []
    seen_mat_ptrs = set()
    for o, _ in kept_meshes:
        for slot in o.material_slots:
            if slot.material and slot.material.name not in seen_mat_ptrs:
                seen_mat_ptrs.add(slot.material.name)
                used_mats.append(slot.material)

    if len(used_mats) > 32:
        raise RuntimeError(f"Too many materials ({len(used_mats)} > 32 StudioMDL limit)!")

    mat_name_map = {}
    mat_infos = []
    used_short = set()
    for idx, m in enumerate(used_mats):
        sn = make_short_mat_name(char_id, idx, m.name)
        while sn in used_short:
            sn = f"{sn[:24]}_{idx}"
        used_short.add(sn)
        mat_name_map[m.name] = sn
        info = compile_material_to_source(m, sn, rel_subdir, work_tex_dir, out_mat_dir, vtex_exe, args.game_dir)
        mat_infos.append(info)

    # 5. Smart Pre-Merge Decimation (ONLY if estimated VVD verts > --max-vvd-verts or --max-tris exceeded)
    def estimate_mesh_vvd_verts(obj):
        me = obj.data
        me.calc_loop_triangles()
        uv_lay = me.uv_layers[0] if len(me.uv_layers) > 0 else None
        uniq = set()
        for tri in me.loop_triangles:
            for li in tri.loops:
                vi = me.loops[li].vertex_index
                uv = uv_lay.data[li].uv if uv_lay else (0.0, 0.0)
                uniq.add((vi, round(uv[0], 4), round(uv[1], 4), tri.material_index))
        return len(uniq), len(me.loop_triangles)

    per_obj_stats = []
    tot_vvd, tot_tris = 0, 0
    for o, _ in kept_meshes:
        nv, nt = estimate_mesh_vvd_verts(o)
        per_obj_stats.append([o, nv, nt])
        tot_vvd += nv
        tot_tris += nt
    print(f"\nStage 3: Pre-merge geometry = {tot_tris:,} tris, ~{tot_vvd:,} est. VVD verts")

    need_dec = (tot_vvd > args.max_vvd_verts) or (args.max_tris > 0 and tot_tris > args.max_tris)
    if need_dec:
        target_vvd = min(args.max_vvd_verts - 2000, tot_vvd)
        # Prioritize decimating high-poly hair/cloth meshes (> 6000 tris) while keeping face/eyes/gloves crisp
        cands = [s for s in per_obj_stats if s[2] > 5000 and not re.search(r"head|eye|teeth|glove", s[0].name, re.I)]
        if not cands:
            cands = [s for s in per_obj_stats if s[2] > 3000]
        excess_vvd = max(tot_vvd - target_vvd, 0)
        cand_vvd = sum(s[1] for s in cands)
        ratio_v = max(0.35, 1.0 - excess_vvd / max(cand_vvd, 1))
        if args.max_tris > 0 and tot_tris > args.max_tris:
            cand_tris = sum(s[2] for s in cands)
            ratio_t = max(0.35, 1.0 - (tot_tris - args.max_tris) / max(cand_tris, 1))
            ratio_v = min(ratio_v, ratio_t)
        print(f"  Applying smart Collapse Decimate (ratio={ratio_v:.3f}) to {len(cands)} high-poly mesh(es)...")
        for s in cands:
            o = s[0]
            bpy.context.view_layer.objects.active = o
            dm = o.modifiers.new("SmartDecimate", "DECIMATE")
            dm.decimate_type = "COLLAPSE"
            dm.ratio = ratio_v
            dm.use_collapse_triangulate = True
            bpy.ops.object.modifier_apply(modifier=dm.name)
            nv, nt = estimate_mesh_vvd_verts(o)
            print(f"    {o.name}: {s[2]:,} -> {nt:,} tris (~{nv:,} VVD verts)")

    # 6. Merge all kept meshes in world-space HU + remap UE4 vertex groups -> ValveBiped 56 bones
    bone_names = [b["name"] for b in vfk_primary["bones"]]
    bone_name_to_idx = vfk_primary["name_to_idx"]
    fallback_vg_log = {}

    verts_co = []
    verts_no = []
    v_weights = []
    tris_data = []
    unweighted_count = 0

    # Pre-compute reference core ValveBiped bone positions (in HU) for any unrigged-vertex fallback
    core_valve_pts = [
        (bone_name_to_idx[vnm], ue_heads_hu[unm])
        for unm, vnm in UE4_TO_VALVE_DIRECT.items()
        if unm in ue_heads_hu and vnm in bone_name_to_idx
    ]
    neck_z = ue_heads_hu["neck_01"].z

    for o, _ in kept_meshes:
        me = o.data
        me.calc_loop_triangles()
        mw = o.matrix_world
        nrm_m = mw.to_3x3().inverted().transposed()
        uv_lay = me.uv_layers[0] if len(me.uv_layers) > 0 else None  # Always UV_SINGLE!
        vmap = {vg.index: vg.name for vg in o.vertex_groups}

        # Map each VG index of this mesh to a ValveBiped bone index
        vg_to_vidx = {}
        for g_idx, g_name in vmap.items():
            vnm = map_ue4_vg_to_valve(g_name, bone_parent_map, fallback_vg_log)
            if vnm and vnm in bone_name_to_idx:
                vg_to_vidx[g_idx] = bone_name_to_idx[vnm]

        v_offset = len(verts_co)
        for v in me.vertices:
            wco = xform_pt(mw @ v.co)
            wno = xform_nrm(nrm_m @ v.normal)
            verts_co.append((wco.x, wco.y, wco.z))
            verts_no.append((wno.x, wno.y, wno.z))

            acc = collections.defaultdict(float)
            for g in v.groups:
                if g.weight > 1e-5 and g.group in vg_to_vidx:
                    acc[vg_to_vidx[g.group]] += float(g.weight)
            if not acc:
                unweighted_count += 1
                if wco.z >= neck_z:
                    acc[bone_name_to_idx["ValveBiped.Bip01_Head1"]] = 1.0
                else:
                    best_bi = min(core_valve_pts, key=lambda t: (t[1] - wco).length_squared)[0]
                    acc[best_bi] = 1.0

            top3 = sorted(acc.items(), key=lambda kv: kv[1], reverse=True)[:3]
            tot_w = sum(w for _, w in top3)
            v_weights.append([(bi, w / tot_w) for bi, w in top3])

        for tri in me.loop_triangles:
            m_slot = o.material_slots[tri.material_index].material if tri.material_index < len(o.material_slots) else None
            mat_sn = mat_name_map[m_slot.name] if m_slot else mat_infos[0]["short_name"]
            v0, v1, v2 = (v_offset + me.loops[li].vertex_index for li in tri.loops)
            if uv_lay:
                uvs = tuple((float(uv_lay.data[li].uv[0]), float(uv_lay.data[li].uv[1])) for li in tri.loops)
            else:
                uvs = ((0.0, 0.0), (0.0, 0.0), (0.0, 0.0))
            tris_data.append((mat_sn, (v0, v1, v2), uvs))

    verts_co = np.array(verts_co, dtype=np.float32)
    verts_no = np.array(verts_no, dtype=np.float32)
    print(
        f"  Merged Body: {len(verts_co):,} verts, {len(tris_data):,} tris, "
        f"unweighted_fallback={unweighted_count}, parent_chain_mapped={len(fallback_vg_log)}"
    )
    if fallback_vg_log:
        sample = list(fallback_vg_log.items())[:12]
        for k, v in sample:
            print(f"    [VG fallback] {k} -> {v}")
        if len(fallback_vg_log) > 12:
            print(f"    ... (+{len(fallback_vg_log) - 12} more)")

    # 7. Stage 4: Build Zero-Rotation-Delta Proportion Trick Rigs & Bake LBS
    print("\nStage 4: Building Zero-Rotation-Delta Proportion Trick & Baking LBS...")
    smd_dir = os.path.join(work_dir, "smd")
    anim_dir = os.path.join(smd_dir, "anims")
    os.makedirs(anim_dir, exist_ok=True)

    def bake_for_skeleton(tag, vfk):
        m_pos, m_rot, t_custom, c_world_M = build_mesh_and_custom_rigs(ue_heads_hu, vfk)
        baked_co, baked_no = compute_lbs_bake(verts_co, verts_no, v_weights, bone_names, m_pos, m_rot, c_world_M)
        # Snap Pelvis.z so lowest baked vertex sits at EXACT Z = 0.000 HU!
        min_bz = float(baked_co[:, 2].min())
        if abs(min_bz) > 1e-5:
            t_custom["ValveBiped.Bip01_Pelvis"].z -= min_bz
            for nm in c_world_M:
                c_world_M[nm] = Matrix.Translation((0.0, 0.0, -min_bz)) @ c_world_M[nm]
            baked_co[:, 2] -= min_bz
        print(
            f"  [{tag}] Baked bounds Z=[{baked_co[:,2].min():.4f}, {baked_co[:,2].max():.3f}] "
            f"X=[{baked_co[:,0].min():.2f}, {baked_co[:,0].max():.2f}] Y=[{baked_co[:,1].min():.2f}, {baked_co[:,1].max():.2f}]"
        )
        ref_mesh_smd = os.path.join(smd_dir, f"{char_id}_reference_{tag}.smd")
        ref_anim_smd = os.path.join(anim_dir, f"reference_{tag}.smd")
        prop_anim_smd = os.path.join(anim_dir, f"proportions_{tag}.smd")
        phys_smd = os.path.join(smd_dir, f"{char_id}_physics_{tag}.smd")
        hbox_qci = os.path.join(smd_dir, f"{char_id}_hitboxes_{tag}.qci")

        write_mesh_smd(ref_mesh_smd, vfk["bones"], t_custom, vfk["rot_xyz_std"], tris_data, baked_co, baked_no, v_weights)
        write_anim_smd(ref_anim_smd, vfk["bones"], vfk["t_std"], vfk["rot_xyz_std"])
        write_anim_smd(prop_anim_smd, vfk["bones"], t_custom, vfk["rot_xyz_std"])
        hulls = build_physics_smd(phys_smd, vfk["bones"], t_custom, vfk["rot_xyz_std"], c_world_M, baked_co, v_weights)
        write_hitboxes_qci(hbox_qci, vfk["bones"], c_world_M, baked_co, v_weights)
        return {
            "tag": tag,
            "vfk": vfk,
            "m_pos": m_pos,
            "m_rot": m_rot,
            "t_custom": t_custom,
            "c_world_M": c_world_M,
            "baked_co": baked_co,
            "hulls": hulls,
            "ref_mesh": os.path.basename(ref_mesh_smd),
            "ref_anim": f"anims/{os.path.basename(ref_anim_smd)}",
            "prop_anim": f"anims/{os.path.basename(prop_anim_smd)}",
            "phys_smd": os.path.basename(phys_smd),
            "hbox_qci": os.path.basename(hbox_qci),
        }

    if args.gender == "male":
        rig_pm = bake_for_skeleton("male", vfk_male)
        rig_hostile = rig_pm
    else:
        rig_pm = bake_for_skeleton("female", vfk_female)
        # Hostile Combine NPCs use combine_soldier_anims.mdl (male m_anm skeleton!)
        rig_hostile = bake_for_skeleton("male", vfk_male)

    # 8. Build Fitted First-Person C-Arms SMD (exact c_arms_citizen 43-bone skeleton)
    carms_smd_path = os.path.join(smd_dir, f"{char_id}_c_arms.smd")
    carms_co, carms_tris = build_c_arms_smd(
        carms_smd_path,
        vfk_carms,
        bone_names,
        rig_pm["m_pos"],
        rig_pm["m_rot"],
        verts_co,
        verts_no,
        v_weights,
        tris_data,
    )

    # 9. Stage 5: Write 4 QCs & Compile via StudioMDL
    print("\nStage 5: Compiling 4 MDLs via StudioMDL...")
    os.makedirs(staging_mdl_dir, exist_ok=True)
    os.makedirs(out_mdl_dir, exist_ok=True)

    pm_inc = ["f_anm.mdl"] if args.gender == "female" else ["m_anm.mdl"]
    fr_inc = (
        ["humans/female_shared.mdl", "humans/female_ss.mdl", "humans/female_gestures.mdl", "humans/female_postures.mdl"]
        if args.gender == "female"
        else ["humans/male_shared.mdl", "humans/male_ss.mdl", "humans/male_gestures.mdl", "humans/male_postures.mdl"]
    )
    ho_inc = ["combine_soldier_anims.mdl"]

    qc_specs = [
        (f"{char_id}_pm.qc", f"{rel_subdir}/{char_id}_pm.mdl", rig_pm, pm_inc),
        (f"{char_id}_npc_friendly.qc", f"{rel_subdir}/{char_id}_npc_friendly.mdl", rig_pm, fr_inc),
        (f"{char_id}_npc_hostile.qc", f"{rel_subdir}/{char_id}_npc_hostile.mdl", rig_hostile, ho_inc),
    ]
    for qc_fn, mdl_rel, rig, incs in qc_specs:
        qc_path = os.path.join(smd_dir, qc_fn)
        qc_txt = (
            f'$modelname "{mdl_rel}"\n'
            f'$bodygroup "body"\n{{\n\tstudio "{rig["ref_mesh"]}"\n}}\n'
            + build_common_body_qc_tail(rel_subdir, rig["ref_anim"], rig["prop_anim"], rig["phys_smd"], rig["hbox_qci"], incs)
        )
        with open(qc_path, "w", encoding="ascii") as f:
            f.write(qc_txt)
        run_studiomdl(studiomdl_exe, args.game_dir, qc_path)

    # C-Arms QC
    carms_qc_path = os.path.join(smd_dir, f"{char_id}_c_arms.qc")
    carms_qc_txt = "\n".join(
        [
            f'$modelname "{rel_subdir}/{char_id}_c_arms.mdl"',
            '$bodygroup "arms"',
            "{",
            f'\tstudio "{char_id}_c_arms.smd"',
            "}",
            '$surfaceprop "flesh"',
            "$mostlyopaque",
            f'$cdmaterials "models/{rel_subdir}/"',
            f'$sequence "idle" "{char_id}_c_arms.smd" fps 30',
            '$includemodel "weapons/c_arms_animations.mdl"',
            "",
        ]
    )
    with open(carms_qc_path, "w", encoding="ascii") as f:
        f.write(carms_qc_txt)
    run_studiomdl(studiomdl_exe, args.game_dir, carms_qc_path)

    # Move ONLY this character's compiled files from staging -> addon/models/<rel_subdir>/
    moved = 0
    for fn in os.listdir(staging_mdl_dir):
        src = os.path.join(staging_mdl_dir, fn)
        dst = os.path.join(out_mdl_dir, fn)
        if os.path.isfile(src):
            shutil.move(src, dst)
            moved += 1
    # Clean ONLY our character's staging dir (NEVER shared parent folder while sibling workers compile!)
    try:
        os.rmdir(staging_mdl_dir)
    except OSError:
        pass
    print(f"  Moved {moved} compiled model files to {out_mdl_dir}")

    # 10. Stage 6: Save clean rigged.blend + render 8 pose/physics/c-arms previews
    print("\nStage 6: Saving rigged.blend & rendering pose stress tests...")
    rigged_path = build_rigged_blend_and_previews(
        work_dir,
        char_id,
        rig_pm["vfk"],
        rig_pm["t_custom"],
        rig_pm["c_world_M"],
        rig_pm["baked_co"],
        tris_data,
        v_weights,
        mat_infos,
        carms_co,
        carms_tris,
        rig_pm["hulls"],
        skip_previews=args.skip_previews,
    )

    # 11. Stage 7: Auto-render 512x512 Friendly & Hostile NPC UI Icons (in isolated work_dir/icons first!)
    if not args.skip_icons:
        print("\nStage 7: Rendering 512x512 Friendly & Hostile NPC UI icons...")
        iso_icons_dir = os.path.join(work_dir, "icons")
        os.makedirs(iso_icons_dir, exist_ok=True)
        os.makedirs(entities_dir, exist_ok=True)
        cmd = [
            bpy.app.binary_path,
            "--background",
            "--python",
            icon_script,
            "--",
            "--blend",
            rigged_path,
            "--mesh",
            "Body",
            "--out-dir",
            iso_icons_dir,
            "--npc-id",
            npc_icon_id,
            "--bust-frac",
            str(args.bust_frac),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"render_npc_icons failed:\n{res.stdout}\n{res.stderr}")
        for suf in ("friendly", "hostile"):
            fn = f"npc_{npc_icon_id}_{suf}.png"
            shutil.copy2(os.path.join(iso_icons_dir, fn), os.path.join(entities_dir, fn))
            print(f"  Installed icon: {os.path.join(entities_dir, fn)}")

    print(f"\nDONE! Character '{char_id}' ported cleanly to {args.addon_dir}")


if __name__ == "__main__":
    main()
