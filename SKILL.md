---
name: gmod-playermodel-npc-pipeline
description: >-
  End-to-end pipeline converting unrigged or rigged 3D character models (GLB/FBX/OBJ/Blend)
  into production-ready Garry's Mod addons with Playermodel, First-Person C-Arms, Friendly NPC
  (npc_citizen), Hostile NPC (npc_combine_s), automated 512x512 Friendly/Hostile Spawnmenu UI icons,
  56-bone ValveBiped rigging with zero-rotation-delta Proportion Trick, 15-solid ragdoll physics,
  and optional APlayBox (模之屋) MMD PMX/FBX/GLB export. Use when turning a 3D model into a GMod
  playermodel/NPC, rigging ValveBiped skeletons, generating GMod NPC UI icons, or packaging rigged
  models for APlayBox/MMD.
---

# GMod Playermodel + Friendly/Hostile NPC + Auto UI Icon Pipeline

Converts any humanoid 3D character mesh (`.glb`, `.fbx`, `.obj`, `.blend`) into a complete, verified Garry's Mod addon — including **automated Friendly/Hostile NPC Spawnmenu UI icons** so the user never has to screenshot or edit UI icons manually.

Before starting, consult detailed engine constants in [references/valve-source-specs.md](./references/valve-source-specs.md) and production gotchas in [references/rigging-pitfalls.md](./references/rigging-pitfalls.md).

---

## Workflow Checklist

```text
Task Progress:
- [ ] Stage 1: Inspect source model, locate Blender & GMod SDK tools, extract ValveBiped reference
- [ ] Stage 2: Weld/decimate mesh (~35k-40k tris, 70 HU) & compile 2K PBR -> Source VTF/VMT
- [ ] Stage 3: Rig 56-bone ValveBiped skeleton + Zero-Rotation-Delta Proportion Trick + Pose Verify
- [ ] Stage 4: Build 15-hull ragdoll PHY, 17 tight hitboxes, fitted C-Arms & compile 4 MDLs
- [ ] Stage 5: Auto-render 512x512 Friendly/Hostile NPC UI icons + generate Lua & addon.json
- [ ] Stage 6: Run binary/icon verification (+ optional APlayBox MMD PMX/FBX/GLB export)
```

---

## Stage 1: Environment & Geometry Analysis

1. Locate `blender.exe` (with bundled Python), GMod `bin/studiomdl.exe`, `bin/vtex.exe`, and `garrysmod/garrysmod_dir.vpk`.
2. Import the source model in Blender headless (`--background --python ...`):
   - Inspect mesh count, triangle/vertex count, boundary/non-manifold edges, existing armature/weights, bounding box, facing axis, and packed PBR textures.
   - Render front/back/side/3-4 previews and inspect via `read_file` to understand body proportions, clothes, hands/fingers, and facing direction.
3. Extract exact official 56-bone `ValveBiped.Bip01_*` local `(pos, rot)` from `models/m_anm.mdl` and 43-bone `c_arms_citizen.mdl` directly from `garrysmod_dir.vpk` using [scripts/vpk_mdl_utils.py](./scripts/vpk_mdl_utils.py).

---

## Stage 2: Mesh Optimization & PBR-to-Source Texture Compilation

1. **Mesh Cleanup & Scaling**:
   - Weld split seams: `bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0001)` (preserves UVs on Loops).
   - Align facing `-Y`, up `+Z`, left `+X`, feet flat at `Z = 0.0`, balanced ankle Y (`~1.5 HU`), total height **`70.0 HU`** (eyes `~64–65 HU`, matching GMod's 64 HU player camera).
   - If > 45k tris, apply **uniform Collapse Decimate** (`use_collapse_triangulate=True`) to **35,000–42,000 tris** (never freeze regions with `invert_vertex_group=True` weight `1.0`). Recalculate outward normals, enable smooth shading, save `mj_clean.blend`, and visually inspect full + face + hand renders.
2. **PBR → Source 2048×2048 VTF/VMT**:
   - Export `*_d.tga` (sRGB BaseColor, opaque alpha), `*_n.tga` (DirectX normal map with **inverted Green channel** `ny = -ny` + roughness/metallic Phong mask in Alpha), and `*_e.tga` (Phong exponent R + metallic albedo tint G).
   - Create empty `.txt` sidecars (never `"normal" "1"` on pre-baked normal maps) and compile via:
     `vtex.exe -nopause -game "<garrysmod>" -outdir "<addon>/materials/models/<id>" "<tga>"`
   - Write `materials/models/<id>/<mat>.vmt` (`VertexLitGeneric` with `$bumpmap`, `$phong`, `$phongexponenttexture`, `$rimlight`).

---

## Stage 3: Precision ValveBiped Rigging & Pose Verification

1. **Measure Exact Landmarks**: Slice the cleaned mesh along Z (legs, crotch, spine, neck, chin, eyes) and X (arms, elbows, wrists, and all 5 fingers individually) to place all 56 `ValveBiped.Bip01_*` joints dead-center inside the mesh (`M_mesh`). Mirror `L → R` symmetrically.
2. **X-Ray Skeleton Check**: Render semi-transparent X-ray overlays (front, side, hand outer/front) and verify every joint and finger phalanx sits dead-center via `read_file`.
3. **Clean Weights (Zero Cross-Region Bleed)**:
   - Compute region-isolated capsule weights (strictly separating arms from torso flank, overhanging belly from thighs, solid head/chin from neck, left leg from right leg, and each of the 5 fingers from adjacent fingers).
   - Run **mesh-edge topological Laplacian smoothing** (14–18 passes on body/limbs, 2 light passes on fingers, 3 passes on chin seam) — feathers joints smoothly without ever bleeding across air gaps.
   - Enforce Source's **max 3 bones/vertex** and normalize to `1.0`.
4. **Zero-Rotation-Delta Proportion Trick**:
   - Build `M_valve_custom` using **exact `m_anm.mdl` local rotations (`rot_std`)** and Fat/Custom segment lengths (`t_custom`), calibrating `Pelvis.z` so feet rest at `Z = 0`.
   - Deform & bake the mesh via LBS from `M_mesh → M_valve_custom` and save `rigged.blend` + `rig_data.npz`.
5. **Visual Pose Stress-Test**: Render 6 true-axis poses (Valve rest front/side, arms raised overhead, forward weapon aim + fist, deep crouch, running stride, unobstructed fist closeup) and inspect via `read_file`. Fix any pinching/pulling before compiling!

---

## Stage 4: Collision Ragdoll, Hitboxes, C-Arms & StudioMDL Compilation

1. **Export Pure-Python SMDs** (avoiding Blender addon issues):
   - `<id>_reference.smd` (bind-pose mesh in `M_valve_custom`, smooth normals, raw Blender UVs, top-3 normalized weights)
   - `anims/reference_male.smd` (`t_std`, `rot_std`) and `anims/proportions.smd` (`t_custom`, `rot_std`)
2. **15-Solid Convex Ragdoll (`<id>_physics.smd`)**: Build 15 shrunk (84–92%) convex hulls for Valve's 15 `male_07.phy` bones (`Pelvis`, `Spine2`, `Head1`, `L/R_UpperArm/Forearm/Hand/Thigh/Calf/Foot`), simplify to ~34 tris each, re-convexify, and visually verify.
3. **17 Custom Hitboxes (`<id>_hitboxes.qci`)**: Compute tight local-space `$hbox` bounds (1.5–98.5th percentile) for hitgroups 1–7.
4. **First-Person C-Arms (`<id>_c_arms.smd`)**: Slice arm+hand faces (`arm_weight >= 0.55`) and fit smoothly onto `c_arms_citizen.mdl`'s exact 43-bone skeleton so every GMod weapon aligns cleanly in first-person view.
5. **Compile All 4 Models** via `studiomdl.exe -game "<garrysmod>" -nop4`:
   - `models/<id>/<id>_pm.mdl` (`$includemodel "m_anm.mdl"`)
   - `models/<id>/<id>_npc_friendly.mdl` (`humans/male_shared.mdl`, `male_ss.mdl`, `male_gestures.mdl`, `male_postures.mdl`)
   - `models/<id>/<id>_npc_hostile.mdl` (`combine_soldier_anims.mdl`)
   - `models/<id>/<id>_c_arms.mdl` (`weapons/c_arms_animations.mdl`)
   - Move compiled files from `<garrysmod>/models/<id>/` into `<addon>/models/<id>/` and delete the empty staging directory.

---

## Stage 5: Automated Friendly/Hostile NPC UI Icons & Lua Registration

**Never leave NPC UI icons missing or ask the user to screenshot them manually!**

1. **Auto-Render 512×512 Friendly & Hostile Spawnmenu Icons** directly from `rigged.blend` using [scripts/render_npc_icons.py](./scripts/render_npc_icons.py):
   ```powershell
   & "<blender.exe>" --background --python "<skill>/scripts/render_npc_icons.py" -- `
     --blend "<path/to/rigged.blend>" `
     --out-dir "<addon>/materials/entities" `
     --npc-id "<id>"
   ```
   - Produces exact `512×512` power-of-two PNGs:
     - `materials/entities/npc_<id>_friendly.png` (bust portrait, vibrant green studio gradient, green rim highlight & accent border)
     - `materials/entities/npc_<id>_hostile.png` (bust portrait, crimson red studio gradient, red rim highlight & accent border)
   - Inspect both PNGs with `read_file` to confirm clean framing and zero clipping. (If the user later supplies custom PNGs, simply resize them to `512×512` and drop them into `materials/entities/npc_<id>_friendly.png` / `_hostile.png`.)

2. **Write `lua/autorun/<id>_playermodel.lua` and `addon.json`**:
   - Register Playermodel (`player_manager.AddValidModel`, `list.Set("PlayerOptionsModel", ...)`) + C-Arms (`player_manager.AddValidHands`).
   - Register Friendly NPC (`Class = "npc_citizen"`, `KeyValues = { citizentype = 4, SquadName = "resistance" }`, `IconOverride = "entities/npc_<id>_friendly.png"`, weapons pistol/smg1/ar2/shotgun/rpg).
   - Register Hostile NPC (`Class = "npc_combine_s"`, `KeyValues = { SquadName = "overwatch", Numgrenades = 5 }`, `IconOverride = "entities/npc_<id>_hostile.png"`, weapons smg1/ar2/shotgun).
   - Add raw source files (`*.glb`, `*.blend`, `*_rigged_export/*`) to `addon.json` `ignore`.

---

## Stage 6: Verification & Optional APlayBox (模之屋) Export

1. **Mandatory Binary & UI Audit**:
   ```powershell
   & "<blender_python.exe>" "<skill>/scripts/verify_gmod_addon.py" "<addon_dir>"
   ```
   Confirm `Errors=0, Warnings=0` (verifies all 4 MDLs, `.vvd`, `.vtx`, 15-solid `.phy`, 56 bones, `proportions` flags `0x0c`, 4 IK chains, 17 hitboxes, `anim_attachment_RH` matrix, VMT/VTF headers, Lua paths, and both 512×512 NPC UI icon PNGs).
2. **Optional Standalone Rigged / APlayBox (模之屋) Export**:
   When the user wants to share/upload the rigged model to APlayBox / MMD / Unity / Blender, run [scripts/export_aplaybox_pmx.py](./scripts/export_aplaybox_pmx.py) to export meter-scale (`~1.77m`) `.blend` / `.fbx` / `.glb` + standard 59-bone Japanese MMD `.pmx` (with Foot/Toe IK & 30 fingers) + ready-to-upload `< 200MB` `.zip` archives, plus 1920×1080 `< 5MB` preview images.
