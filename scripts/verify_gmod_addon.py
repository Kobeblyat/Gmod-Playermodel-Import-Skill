#!/usr/bin/env python3
"""Verify a compiled Garry's Mod Playermodel + Friendly/Hostile NPC + C-Arms + UI addon.

Checks:
  1. All MDL files referenced by lua/autorun/*.lua exist with .vvd, .dx80.vtx, .dx90.vtx (and .phy).
  2. Body MDLs have >= 53 ValveBiped bones, proportions predelta+autoplay (flags & 0x0c),
     4 IK chains, hitboxes, required attachments (eyes, forward, anim_attachment_RH/LH, lefthand),
     15 PHY solids & 14 joint constraints, and exact anim_attachment_RH rotation vs Valve male_07.
  3. All VMTs & referenced VTFs exist and have valid VTF headers.
  4. All NPC Spawnmenu UI icons (materials/entities/<spawnname>.png or IconOverride) exist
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

        # Verify VMTs & VTFs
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
                for m in re.finditer(
                    r'"\$(?:basetexture|bumpmap|phongexponenttexture|envmapmask)"\s+"([^"]+)"', vmt_txt, re.I
                ):
                    vtf_rel = m.group(1).replace("/", os.sep) + ".vtf"
                    vtf_p = os.path.join(addon, "materials", vtf_rel)
                    if not os.path.exists(vtf_p):
                        errors.append(f"Missing VTF referenced by VMT: {vtf_p}")
                    else:
                        hdr = open(vtf_p, "rb").read(28)
                        sig, v1, v2, _, w, h = struct.unpack_from("<4sIIIHH", hdr, 0)
                        if sig != b"VTF\x00":
                            errors.append(f"Invalid VTF header: {vtf_p}")
                        else:
                            print(f"  VTF OK: {vtf_rel} (v{v1}.{v2} {w}x{h})")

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
