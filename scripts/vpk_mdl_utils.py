#!/usr/bin/env python3
"""Pure-Python Valve VPK reader & MDL v48 / VVD / PHY binary inspector.

Zero external dependencies. Used to extract official ValveBiped reference
skeletons, attachments, hitboxes, IK chains, and ragdoll physics constraints
directly from Garry's Mod's own VPK archives.
"""

import os
import re
import struct


def _read_cstr_stream(f):
    buf = bytearray()
    while True:
        b = f.read(1)
        if not b or b == b"\x00":
            break
        buf.extend(b)
    return buf.decode("latin-1")


def read_cstr(data, offset):
    end = data.find(b"\x00", offset)
    return data[offset:end].decode("latin-1")


def read_vpk_dir(vpk_path):
    """Return dict mapping lowercase relative path -> (archive_idx, offset, length, preload)."""
    entries = {}
    with open(vpk_path, "rb") as f:
        sig, ver, tree_size = struct.unpack("<III", f.read(12))
        if sig != 0x55AA1234:
            raise ValueError(f"Invalid VPK signature {hex(sig)} in {vpk_path}")
        if ver == 2:
            f.read(16)
        while True:
            ext = _read_cstr_stream(f)
            if not ext:
                break
            while True:
                path = _read_cstr_stream(f)
                if not path:
                    break
                while True:
                    name = _read_cstr_stream(f)
                    if not name:
                        break
                    crc, preload_bytes, arch_idx, entry_off, entry_len, _ = struct.unpack(
                        "<IHHIIH", f.read(18)
                    )
                    preload = f.read(preload_bytes) if preload_bytes else b""
                    full = f"{path}/{name}.{ext}" if path != " " else f"{name}.{ext}"
                    entries[full.lower()] = (arch_idx, entry_off, entry_len, preload)
    return entries


def extract_vpk_file(vpk_path, entry):
    """Extract raw bytes of a single VPK entry."""
    arch_idx, entry_off, entry_len, preload = entry
    data = bytearray(preload)
    if entry_len > 0:
        if arch_idx == 0x7FFF:
            with open(vpk_path, "rb") as f:
                _, ver, tree_size = struct.unpack("<III", f.read(12))
                hdr_size = 12 + (16 if ver == 2 else 0)
                f.seek(hdr_size + tree_size + entry_off)
                data.extend(f.read(entry_len))
        else:
            arch_path = vpk_path.replace("_dir.vpk", f"_{arch_idx:03d}.vpk")
            with open(arch_path, "rb") as f:
                f.seek(entry_off)
                data.extend(f.read(entry_len))
    return bytes(data)


def load_mdl_bones(mdl_bytes):
    """Parse mstudiobone_t array from a Valve MDL v44-v49 buffer.

    Returns list of dicts: {idx, name, parent, pos, quat_xyzw, rot_xyz}.
    """
    sig, ver = struct.unpack_from("<4sI", mdl_bytes, 0)
    if sig != b"IDST":
        raise ValueError(f"Not a Valve MDL file (sig={sig})")
    numbones, boneindex = struct.unpack_from("<ii", mdl_bytes, 156)
    bones = []
    for i in range(numbones):
        off = boneindex + i * 216
        szni, parent = struct.unpack_from("<ii", mdl_bytes, off)
        name = read_cstr(mdl_bytes, off + szni)
        pos = struct.unpack_from("<3f", mdl_bytes, off + 32)
        quat = struct.unpack_from("<4f", mdl_bytes, off + 44)
        rot = struct.unpack_from("<3f", mdl_bytes, off + 60)
        bones.append(
            {
                "idx": i,
                "name": name,
                "parent": parent,
                "pos": pos,
                "quat_xyzw": quat,
                "rot_xyz": rot,
            }
        )
    return bones


def load_mdl_summary(mdl_bytes):
    """Parse key MDL header tables (bones, sequences, hitboxes, attachments, IK, materials)."""
    sig, ver = struct.unpack_from("<4sI", mdl_bytes, 0)
    if sig != b"IDST":
        raise ValueError(f"Bad MDL signature: {sig}")
    bones = load_mdl_bones(mdl_bytes)
    bnames = [b["name"] for b in bones]

    numhbs, hbsidx = struct.unpack_from("<ii", mdl_bytes, 172)
    numseq, seqidx = struct.unpack_from("<ii", mdl_bytes, 188)
    numtex, texidx = struct.unpack_from("<ii", mdl_bytes, 204)
    numcdtex, cdtexidx = struct.unpack_from("<ii", mdl_bytes, 212)
    numatt, attidx = struct.unpack_from("<ii", mdl_bytes, 240)
    numik, ikidx = struct.unpack_from("<ii", mdl_bytes, 284)

    textures = []
    for i in range(numtex):
        off = texidx + i * 64
        ni = struct.unpack_from("<i", mdl_bytes, off)[0]
        textures.append(read_cstr(mdl_bytes, off + ni))

    cdmaterials = []
    for i in range(numcdtex):
        toff = struct.unpack_from("<i", mdl_bytes, cdtexidx + i * 4)[0]
        cdmaterials.append(read_cstr(mdl_bytes, toff))

    sequences = []
    for i in range(numseq):
        off = seqidx + i * 212
        _, li, ai, fl = struct.unpack_from("<iiii", mdl_bytes, off)
        sequences.append(
            (read_cstr(mdl_bytes, off + li), read_cstr(mdl_bytes, off + ai) if ai else "", fl)
        )

    attachments = {}
    for i in range(numatt):
        off = attidx + i * 92
        ni, fl, lb = struct.unpack_from("<iii", mdl_bytes, off)
        nm = read_cstr(mdl_bytes, off + ni)
        mat = struct.unpack_from("<12f", mdl_bytes, off + 12)
        attachments[nm] = (bnames[lb] if 0 <= lb < len(bnames) else str(lb), mat)

    num_hitboxes = struct.unpack_from("<iii", mdl_bytes, hbsidx)[1] if numhbs > 0 else 0
    mdl_refs = sorted(
        set(
            m.group().decode("latin-1").lower()
            for m in re.finditer(rb"[a-zA-Z0-9_/\\.-]+\.mdl", mdl_bytes)
        )
    )
    return {
        "version": ver,
        "bones": bones,
        "sequences": sequences,
        "textures": textures,
        "cdmaterials": cdmaterials,
        "attachments": attachments,
        "num_hitboxes": num_hitboxes,
        "num_ikchains": numik,
        "mdl_refs": mdl_refs,
    }


def read_vvd_bounds(vvd_bytes):
    """Return (vertex_count, (min_x, min_y, min_z), (max_x, max_y, max_z))."""
    nv = struct.unpack_from("<i", vvd_bytes, 16)[0]
    vstart = struct.unpack_from("<i", vvd_bytes, 56)[0]
    xs, ys, zs = [], [], []
    for i in range(nv):
        px, py, pz = struct.unpack_from("<3f", vvd_bytes, vstart + i * 48 + 16)
        xs.append(px)
        ys.append(py)
        zs.append(pz)
    return nv, (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def parse_phy_text(phy_bytes):
    """Return (solid_names, num_constraints) from Valve .phy collision text block."""
    idx = phy_bytes.find(b"solid {")
    if idx < 0:
        return [], 0
    txt = phy_bytes[idx:].decode("latin-1", errors="ignore")
    solids = re.findall(r'"name"\s+"([^"]+)"', txt)
    constraints = len(re.findall(r"ragdollconstraint\s*\{", txt))
    return solids, constraints
