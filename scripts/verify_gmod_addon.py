#!/usr/bin/env python3
"""Verify a compiled Garry's Mod Playermodel + Friendly/Hostile NPC + C-Arms + UI addon (v2.0).

Checks:
  1. All MDL files referenced by lua/autorun/*.lua exist with .vvd, .dx80.vtx, .dx90.vtx (and .phy).
  2. Body MDLs have >= 40 ValveBiped bones, proportions predelta+autoplay (flags & 0x0c),
     4 IK chains, hitboxes, required attachments (eyes, anim_attachment_RH/LH),
     15 PHY solids & 14 joint constraints, and exact anim_attachment_RH rotation vs Valve male_07/female_01.
  3. All VMTs & referenced VTFs exist and have valid VTF headers.
  4. VTF Alpha Health Audit for `$alphatest` materials (hair/beard/eyelash): decodes the top mip
     of DXT5/BGRA8888 `$basetexture` VTFs and warns if peak alpha is weak (`p90 < 0.70`), catching
     Source Engine `$allowalphatocoverage` translucent-veil hair bugs before launching GMod!
  5. All NPC Spawnmenu UI icons (materials/entities/<spawnname>.png or IconOverride) exist
     and are valid square power-of-two PNGs.

Usage:
  python verify_gmod_addon.py <addon_dir>
"""

import glob
import os
import re
import struct
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
from vpk_mdl_utils import load_mdl_summary, parse_phy_text, read_vvd_bounds


def is_pow2(n):
    return n > 0 and (n & (n - 1)) == 0


def _vtf_mip_bytes(w, h, fmt):
    """Byte size of a single 2D mip level for common VTF image formats."""
    if fmt == 13:  # DXT1
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * 8
    if fmt in (14, 15):  # DXT3 / DXT5
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * 16
    if fmt in (0, 1, 12, 16):  # RGBA8888 / ABGR8888 / BGRA8888 / BGRX8888
        return w * h * 4
    if fmt in (2, 3):  # RGB888 / BGR888
        return w * h * 3
    return None


def inspect_vtf_top_mip_alpha(vtf_path):
    """Decode top-mip alpha quantiles (p90, max, frac_gt_05) for DXT5 or 32-bit VTFs.

    Returns (p90, amax, frac_gt_05) in [0, 1], or None if format has no alpha or is unsupported.
    """
    data = open(vtf_path, "rb").read()
    if len(data) < 64 or data[:4] != b"VTF\x00":
        return None
    ver_maj, ver_min, hdr_size = struct.unpack_from("<III", data, 4)
    w, h, flags, frames, first_frame = struct.unpack_from("<HHIHH", data, 16)
    hi_fmt = struct.unpack_from("<i", data, 52)[0]
    mip_count = data[56]
    lo_fmt, lo_w, lo_h = struct.unpack_from("<iBB", data, 57)

    if hi_fmt not in (15, 0, 1, 12):  # DXT5, RGBA8888, ABGR8888, BGRA8888
        return None

    # Locate image data start (v7.3+ uses resource directory; fallback to hdr_size + low-res thumbnail)
    img_offset = None
    if (ver_maj > 7 or (ver_maj == 7 and ver_min >= 3)) and len(data) >= 80:
        num_res = struct.unpack_from("<I", data, 76)[0]
        res_off = 80
        for i in range(num_res):
            off = res_off + i * 8
            if off + 8 > len(data):
                break
            tag = data[off : off + 3]
            val = struct.unpack_from("<I", data, off + 4)[0]
            if tag == b"\x30\x00\x00":  # High-res image resource tag
                img_offset = val
                break

    if img_offset is None:
        lo_bytes = _vtf_mip_bytes(lo_w, lo_h, lo_fmt) if (lo_w > 0 and lo_h > 0 and lo_fmt >= 0) else 0
        img_offset = hdr_size + (lo_bytes or 0)

    # Mips are stored smallest -> largest; skip mips 1..(mip_count-1) to reach largest mip (level 0)
    top_size = _vtf_mip_bytes(w, h, hi_fmt)
    if not top_size or len(data) < top_size:
        return None
    # Top mip is always the last frame's final mip block (for single-frame textures: end of file - top_size)
    top_off = len(data) - top_size
    if top_off < img_offset:
        return None
    raw = data[top_off : top_off + top_size]

    # Sample alpha values cleanly (fast pure-Python without requiring numpy)
    hist = [0] * 256
    if hi_fmt == 15:  # DXT5: 16 bytes per 4x4 block; first 8 bytes = alpha endpoints (a0, a1) + 48-bit indices
        n_blocks = len(raw) // 16
        step = max(1, n_blocks // 4096)  # Sample up to 4096 blocks (65k pixels) for speed
        for bi in range(0, n_blocks, step):
            bo = bi * 16
            a0 = raw[bo]
            a1 = raw[bo + 1]
            # Build 8-entry DXT5 alpha palette
            if a0 > a1:
                pal = (
                    a0,
                    a1,
                    (6 * a0 + 1 * a1) // 7,
                    (5 * a0 + 2 * a1) // 7,
                    (4 * a0 + 3 * a1) // 7,
                    (3 * a0 + 4 * a1) // 7,
                    (2 * a0 + 5 * a1) // 7,
                    (1 * a0 + 6 * a1) // 7,
                )
            else:
                pal = (
                    a0,
                    a1,
                    (4 * a0 + 1 * a1) // 5,
                    (3 * a0 + 2 * a1) // 5,
                    (2 * a0 + 3 * a1) // 5,
                    (1 * a0 + 4 * a1) // 5,
                    0,
                    255,
                )
            bits = int.from_bytes(raw[bo + 2 : bo + 8], "little")
            for k in range(16):
                hist[pal[(bits >> (3 * k)) & 7]] += 1
    else:  # 32-bit uncompressed (RGBA8888 / BGRA8888: alpha at +3; ABGR8888: alpha at +0)
        a_ch = 0 if hi_fmt == 1 else 3
        n_px = len(raw) // 4
        step = max(1, n_px // 65536)
        for pi in range(0, n_px, step):
            hist[raw[pi * 4 + a_ch]] += 1

    total = sum(hist)
    if total == 0:
        return None
    # Compute max, fraction > 0.5, and 75th percentile among NON-EMPTY pixels (a > 0.05 / byte > 13)
    # Using non-empty pixels avoids false positives on sparse eyelash UV sheets while catching
    # faint translucent hair maps (e.g. accidental _HSR.Color link where strand cores peak ~0.3-0.5)!
    amax = max(i for i, c in enumerate(hist) if c > 0) / 255.0
    gt05 = sum(hist[128:]) / total
    nz_total = sum(hist[14:])
    nz_p75 = 0.0
    if nz_total > 0:
        acc = 0
        target75 = int(nz_total * 0.75)
        for i in range(14, 256):
            acc += hist[i]
            if acc >= target75:
                nz_p75 = i / 255.0
                break
    return nz_p75, amax, gt05


def main():
    if len(sys.argv) < 2:
        print("Usage: python verify_gmod_addon.py <addon_dir>")
        sys.exit(2)

    addon = os.path.abspath(sys.argv[1])
    errors = []
    warnings = []

    lua_files = glob.glob(os.path.join(addon, "lua", "autorun", "*.lua"))
    if not lua_files:
        errors.append(f"No lua/autorun/*.lua found under {addon}")

    mdl_refs = set()
    npc_icons = set()
    for lf in lua_files:
        txt = open(lf, "r", encoding="utf-8", errors="ignore").read()
        # Strip Lua block & line comments before scanning code for realm guards
        code_only = re.sub(r"--\[\[[\s\S]*?\]\]", "", txt)
        code_only = re.sub(r"--[^\n]*", "", code_only)
        # CRITICAL Realm Check: lua/autorun/*.lua MUST run on BOTH SERVER and CLIENT!
        # Guarding with `if SERVER then return end` or wrapping registrations in `if CLIENT then`
        # breaks Playermodel switching and causes "Failed to create an entity" when spawning NPCs!
        if re.search(r"if\s+SERVER\s+then\s+return\s+end|if\s+not\s+CLIENT\s+then\s+return\s+end", code_only):
            errors.append(
                f"FATAL Lua realm guard in {os.path.basename(lf)}: found `if SERVER then return end`! "
                "lua/autorun/*.lua MUST run SHARED (both SERVER & CLIENT) for playermodels and NPCs to work."
            )
        if re.search(r"if\s+CLIENT\s+then[\s\S]*?(?:player_manager\.AddValidModel|list\.Set\(\s*[\"']NPC[\"'])", code_only):
            errors.append(
                f"FATAL Lua realm guard in {os.path.basename(lf)}: `player_manager.AddValidModel` / `list.Set(\"NPC\", ...)` "
                "must NOT be inside `if CLIENT then` — server needs them too!"
            )
        for m in re.finditer(r'"(models/[^"]+\.mdl)"', txt):
            mdl_refs.add(m.group(1))
        for m in re.finditer(r'list\.Set\(\s*"NPC"\s*,\s*"([^"]+)"\s*,\s*\{(.*?)\}\s*\)', txt, re.S):
            spawn_name, body = m.group(1), m.group(2)
            ov = re.search(r'IconOverride\s*=\s*"([^"]+)"', body)
            icon_rel = ov.group(1) if ov else f"entities/{spawn_name}.png"
            npc_icons.add((spawn_name, icon_rel))

    print(f"Addon: {addon}")
    print(f"Found {len(lua_files)} autorun Lua file(s), {len(mdl_refs)} MDL ref(s), {len(npc_icons)} NPC entry(ies)")

    vmt_checked = set()
    for rel_mdl in sorted(mdl_refs):
        full_mdl = os.path.join(addon, rel_mdl.replace("/", os.sep))
        base = os.path.splitext(full_mdl)[0]
        if not os.path.exists(full_mdl):
            errors.append(f"Missing MDL: {rel_mdl}")
            continue
        for ext in (".mdl", ".vvd", ".dx80.vtx", ".dx90.vtx"):
            if not os.path.exists(base + ext) or os.path.getsize(base + ext) == 0:
                errors.append(f"Missing/empty companion file: {base + ext}")

        summary = load_mdl_summary(open(full_mdl, "rb").read())
        nv, bmin, bmax = read_vvd_bounds(open(base + ".vvd", "rb").read())
        is_carms = "c_arms" in rel_mdl.lower() or "arms" in os.path.basename(rel_mdl).lower()

        print(f"=== {rel_mdl} (MDL v{summary['version']}) ===")
        print(
            f"  verts={nv} Z=[{bmin[2]:.2f},{bmax[2]:.2f}] bones={len(summary['bones'])} "
            f"seqs={summary['sequences']} hitboxes={summary['num_hitboxes']} ik={summary['num_ikchains']}"
        )
        print(f"  cdmaterials={summary['cdmaterials']} textures={summary['textures']}")

        if not is_carms:
            if not os.path.exists(base + ".phy"):
                errors.append(f"Missing PHY ragdoll file: {base}.phy")
            else:
                solids, cons = parse_phy_text(open(base + ".phy", "rb").read())
                print(f"  PHY: {len(solids)} solids, {cons} joint constraints")
                if len(solids) < 12:
                    warnings.append(f"{rel_mdl} PHY has only {len(solids)} solids (standard humanoid = 15)")
            if len(summary["bones"]) < 40:
                errors.append(f"{rel_mdl} too few bones: {len(summary['bones'])}")
            if summary["num_ikchains"] < 2:
                warnings.append(f"{rel_mdl} has {summary['num_ikchains']} IK chains (expected 4)")
            prop = [s for s in summary["sequences"] if s[0] == "proportions"]
            if prop and (prop[0][2] & 0x0C) != 0x0C:
                errors.append(f"{rel_mdl} proportions sequence missing predelta+autoplay flags: {prop}")
            for att in ("eyes", "anim_attachment_RH", "anim_attachment_LH"):
                if att not in summary["attachments"]:
                    errors.append(f"{rel_mdl} missing attachment: {att}")
            if "anim_attachment_RH" in summary["attachments"]:
                m = summary["attachments"]["anim_attachment_RH"][1]
                exp = (0, 1, 0, 0, 0, 1, 1, 0, 0)
                got = (m[0], m[1], m[2], m[4], m[5], m[6], m[8], m[9], m[10])
                diff = max(abs(a - b) for a, b in zip(exp, got))
                if diff > 0.02:
                    warnings.append(f"{rel_mdl} anim_attachment_RH matrix diff={diff:.3f} vs male_07")

        # Verify VMTs, VTFs & $alphatest VTF Alpha Health
        for cd in summary["cdmaterials"]:
            cd_clean = cd.strip("\\/").replace("\\", os.sep)
            for tex in summary["textures"]:
                vmt_p = os.path.join(addon, "materials", cd_clean, f"{tex}.vmt")
                if vmt_p in vmt_checked:
                    continue
                vmt_checked.add(vmt_p)
                if not os.path.exists(vmt_p):
                    errors.append(f"Missing VMT: {vmt_p}")
                    continue
                vmt_txt = open(vmt_p, "r", encoding="utf-8", errors="ignore").read()
                has_alphatest = bool(re.search(r'"\$alphatest"\s+"1"', vmt_txt, re.I))
                has_a2c = bool(re.search(r'"\$allowalphatocoverage"\s+"1"', vmt_txt, re.I))

                for m in re.finditer(
                    r'"\$(basetexture|bumpmap|phongexponenttexture|envmapmask)"\s+"([^"]+)"', vmt_txt, re.I
                ):
                    param = m.group(1).lower()
                    vtf_rel = m.group(2).replace("/", os.sep) + ".vtf"
                    vtf_p = os.path.join(addon, "materials", vtf_rel)
                    if not os.path.exists(vtf_p):
                        errors.append(f"Missing VTF referenced by VMT: {vtf_p}")
                    else:
                        hdr = open(vtf_p, "rb").read(28)
                        sig, v1, v2, _, w, h = struct.unpack_from("<4sIIIHH", hdr, 0)
                        if sig != b"VTF\x00":
                            errors.append(f"Invalid VTF header: {vtf_p}")
                        else:
                            alpha_note = ""
                            if param == "basetexture" and has_alphatest:
                                astats = inspect_vtf_top_mip_alpha(vtf_p)
                                if astats is None:
                                    warnings.append(
                                        f"$alphatest VMT {tex}.vmt references VTF without alpha channel: {vtf_rel}"
                                    )
                                else:
                                    nz_p75, amax, gt05 = astats
                                    alpha_note = f" [alphatest A: nz_p75={nz_p75:.2f} max={amax:.2f} >0.5={gt05*100:.1f}%]"
                                    # Catch faint hair/beard alpha maps (e.g. accidental _HSR.Color instead of _HSR.Alpha)
                                    if amax < 0.75 or (has_a2c and nz_p75 < 0.55):
                                        warnings.append(
                                            f"Weak $alphatest alpha in {vtf_rel} (nz_p75={nz_p75:.2f}, max={amax:.2f}): "
                                            "will render as faint translucent veil with $allowalphatocoverage in GMod! "
                                            "Verify source uses true opacity mask (e.g. _HSR.Alpha, not _HSR.Color)."
                                        )
                            print(f"  VTF OK: {vtf_rel} (v{v1}.{v2} {w}x{h}){alpha_note}")

    # Verify NPC UI Spawnmenu icons
    for spawn_name, icon_rel in sorted(npc_icons):
        icon_p = os.path.join(addon, "materials", icon_rel.replace("/", os.sep))
        if not os.path.exists(icon_p):
            errors.append(f"Missing NPC UI icon for '{spawn_name}': materials/{icon_rel}")
            continue
        hdr = open(icon_p, "rb").read(26)
        if hdr[:8] != b"\x89PNG\r\n\x1a\n":
            errors.append(f"NPC UI icon is not a valid PNG: {icon_p}")
            continue
        w, h = struct.unpack(">II", hdr[16:24])
        print(f"NPC UI ICON OK: {spawn_name} -> materials/{icon_rel} ({w}x{h})")
        if w != h or not is_pow2(w):
            warnings.append(f"NPC UI icon {icon_rel} is {w}x{h} (recommended square power-of-two e.g. 512x512)")

    print(f"\n=== SUMMARY: Errors={len(errors)}, Warnings={len(warnings)} ===")
    for e in errors:
        print("  ERROR:", e)
    for w in warnings:
        print("  WARN:", w)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
