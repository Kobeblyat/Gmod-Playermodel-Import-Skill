---
name: gmod-playermodel-npc-pipeline
description: >-
  End-to-end pipeline converting unrigged or pre-rigged (UE4/FBX/Blend/GLB/OBJ) 3D humanoid
  character models into production-ready Garry's Mod addons with Male/Female Playermodels,
  First-Person C-Arms, Friendly NPC (npc_citizen), Hostile NPC (npc_combine_s), automated 512x512
  Friendly/Hostile Spawnmenu UI icons, 56-bone ValveBiped rigging with zero-rotation-delta
  Proportion Trick, 15-solid convex ragdoll physics, VTF alpha health auditing, and optional
  APlayBox (模之屋) MMD PMX/FBX/GLB export. Supports single characters and parallel multi-character
  batch packs.
---

# GMod Playermodel + Friendly/Hostile NPC + Auto UI Icon Pipeline (v2.1)

Converts any humanoid 3D character mesh (`.glb`, `.fbx`, `.obj`, `.blend`) — whether **unrigged static sculpts** or **pre-rigged multi-material game assets (UE4 / Mixamo / Unity)** — into a complete, binary-verified Garry's Mod addon, including **automated 512×512 Friendly/Hostile NPC Spawnmenu UI icons**.

Before starting, consult engine constants in [references/valve-source-specs.md](./references/valve-source-specs.md) and production gotchas in [references/rigging-pitfalls.md](./references/rigging-pitfalls.md).

---

## Hard Rules for All Agents (Zero-Hallucination Guardrails)

1. **NEVER hand-write SMD, `.phy` collision, `$collisionjoints` QC, or `lua/autorun/*.lua` serializers from scratch**:
   - **Path A (Unrigged / Custom Rig)**: MUST import [scripts/source_build_kit.py](./scripts/source_build_kit.py) (`load_or_extract_valve_refs`, `find_5_finger_tips_from_hand_mesh`, `build_zero_delta_rig`, `bake_lbs_mesh`, `write_anim_smd`, `write_mesh_smd`, `build_15_solid_physics_smd`, `write_hitboxes_qci`, `build_fitted_carms_smd`, `make_body_qc`, `compile_qc_and_assert_phy`, `write_shared_lua_and_addon_json`).
   - **Path B (Pre-Rigged UE4 / Game Character)**: MUST run [scripts/ue4_retarget_pipeline.py](./scripts/ue4_retarget_pipeline.py).
   - Hand-written SMD writers routinely omit `<num_links>` (crashing `studiomdl.exe` with `EXCEPTION_ACCESS_VIOLATION` or producing 0-byte `.phy`), and hand-written Lua routinely adds `if SERVER then return end` (breaking playermodels and causing `"Failed to create an entity"` when spawning NPCs).
2. **NEVER spend >2 turns manually slicing unrigged hand/finger coordinates**:
   - Call `source_build_kit.find_5_finger_tips_from_hand_mesh(verts_np, edges_list, wrist_pos, hand_dir, side)` to automatically isolate all 5 fingers via connected components in `<1s`.
3. **NEVER deliver an addon with `Errors > 0` or missing `.phy` ragdolls**:
   - All 3 body MDLs (`_pm`, `_npc_friendly`, `_npc_hostile`) MUST compile with `Collision model completed.` and pass `verify_gmod_addon.py` with **`Errors=0`** (including 15-solid `.phy` ragdolls and SHARED-realm Lua). If a compile or audit error occurs, fix the root cause — never remove `$collisionjoints` or ship broken models!

---

## Workflow Checklist

```text
Task Progress:
- [ ] Stage 1: Inspect source model(s), detect rig/gender/duplicates, extract ValveBiped VPK refs
- [ ] Stage 2: Clean/optimize mesh (70 HU, <55k VVD verts) & compile PBR -> Source VTF/VMT
- [ ] Stage 3: Rig/Retarget 56-bone ValveBiped + Zero-Rotation-Delta Proportion Trick + Pose Verify
- [ ] Stage 4: Build 15-hull ragdoll PHY, 17 tight hitboxes, fitted C-Arms & compile 4 MDLs
- [ ] Stage 5: Auto-render 512x512 Friendly/Hostile NPC UI icons + generate Lua & addon.json
- [ ] Stage 6: Run binary, VTF alpha health & icon audit (+ optional APlayBox MMD export)
```

---

## Stage 1: Environment & Geometry Analysis

1. Locate `blender.exe` (with bundled Python), GMod `bin/studiomdl.exe`, `bin/vtex.exe`, and `garrysmod/garrysmod_dir.vpk`.
2. Inspect the source model(s) in Blender headless (`--background --python ...`):
   - **Detect Pipeline Path**:
     - **Path A (Unrigged / Static Sculpt, e.g. `.glb`/`.obj`)**: No valid humanoid armature/weights → proceed with Stage 2 weld/decimate + Stage 3 scratch rigging.
     - **Path B (Pre-Rigged Game Character, e.g. UE4 `.blend`/`.fbx`)**: Already has humanoid armature (`pelvis`, `spine_01..03`, `clavicle_l/r`, `upperarm_l/r`, `lowerarm_l/r`, `hand_l/r`, `thigh_l/r`, `calf_l/r`, `foot_l/r`, fingers) + studio weights → use [scripts/ue4_retarget_pipeline.py](./scripts/ue4_retarget_pipeline.py) to retarget weights & joints directly (5–10× faster and preserves studio-grade cloth/finger skinning!).
   - **Check Dirty-Scene Traps**: Detect side-by-side duplicate copies (`X` clusters), overlapping toggle variants (`Hoody_ON`/`OFF`), loose floating weapons (`WP_*`), multi-UV layers (`UV_SINGLE` = `uv_layers[0]`), and multiple armatures (select the main humanoid armature containing `pelvis` + `foot` + `hand`, never a 2-bone glasses/accessory armature).
   - **Detect Gender**: Male characters use `m_anm.mdl` + `humans/male_shared.mdl` + `combine_soldier_anims.mdl`. Female characters use a **dual zero-rotation-delta bake**: `f_anm.mdl` + `humans/female_shared/ss/gestures/postures.mdl` for Playermodel & Friendly NPC, and `m_anm.mdl` + `combine_soldier_anims.mdl` for Hostile Combine NPC.
   - Render front/back/side/3-4 previews and inspect via `read_file`.
3. Extract official 56-bone `ValveBiped.Bip01_*` (`models/m_anm.mdl`, `models/f_anm.mdl`) and 43-bone `models/weapons/c_arms_citizen.mdl` from `garrysmod_dir.vpk` using [scripts/vpk_mdl_utils.py](./scripts/vpk_mdl_utils.py).

---

## Stage 2: Mesh Optimization & PBR-to-Source Texture Compilation

1. **Mesh Cleanup & Scaling**:
   - Unrigged sculpts: weld split seams `bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0001)` before decimating; if > 45k tris, apply **uniform Collapse Decimate** (`use_collapse_triangulate=True`) to **35,000–42,000 tris**.
   - Pre-rigged multi-mesh game assets: merge visible character meshes in world space (preserving all material slots & vertex groups, `<= 32` materials); decimate ONLY if estimated `.vvd` vertex count exceeds `55,000` (keeping face/eyes/gloves crisp).
   - Align facing `-Y`, up `+Z`, left `+X`, feet flat at `Z = 0.0`, balanced ankle Y (`~1.5–1.8 HU`), total height **`70.0 HU`** (eyes `~64–65 HU`).
2. **PBR → Source VTF/VMT**:
   - **Normal Map Convention (CRITICAL)**:
     - glTF / Blender OpenGL normal maps (`+Y` up) → **invert Green channel** (`ny = -ny`).
     - Unreal Engine / game-extracted `_N` / `_NR` maps (identifiable by an `Invert Color` node on Green in Blender) are **ALREADY DirectX BC5 (`-Y` down)** → **DO NOT double-invert Green!** Reconstruct `nz = sqrt(max(0, 1 - nx² - ny²))`.
   - **Multi-Material / Hair / Glasses Handling**:
     - Preserve native power-of-two sizes (`<= 1024` for multi-material packs, `2048` for single-atlas characters; never upscale 256px maps to 2K).
     - Honor Blender `HUE_SAT` linear Value boosts and gentle AO (`_MAR.G`); ignore unlinked `MIX_RGB Color2` (prevents darkened skin); clamp metallic to `0` on skin/head/organic materials.
     - **Hair / Beard / Eyelash**: Always verify the opacity source is a true `0..1` alpha mask (e.g., `_HSR.Alpha`, **NOT** `_HSR.Color` RGB gradient!). If hair alpha peaks `< 0.7`, `$allowalphatocoverage "1"` renders hair as translucent mist in-game. Use `"$alphatest" "1"`, `"$alphatestreference" "0.35"`, `"$allowalphatocoverage" "1"`, `"$nocull" "1"`.
     - **Glasses**: Only set `"$translucent" "1"` on actual transparent lenses (`Transmission > 0.1` or real alpha `< 0.92`), never on opaque frames.
   - Create empty `.txt` sidecars (never `"normal" "1"` on baked normals) and compile via:
     `vtex.exe -nopause -game "<garrysmod>" -outdir "<addon>/materials/models/<subdir>" "<tga>"`

---

## Stage 3: Precision ValveBiped Rigging / Retargeting & Pose Verification

- **Path A (Unrigged Sculpt)**:
  1. Slice mesh along Z and X to place body/limb joints dead-center (`M_mesh`), use `source_build_kit.find_5_finger_tips_from_hand_mesh(...)` to detect all 5 finger `(base, tip)` pairs automatically in `<1s` (never manually slice fingers for >2 turns), match `Foot → Toe0` pitch so shoes stay flat, mirror `L → R`, and verify via X-Ray overlays.
  2. Compute region-isolated capsule weights (strictly separating arms/torso, skirt/thighs with smooth center `Pelvis + L/R_Thigh` blend, head/hanging hair vs jacket collar via **per-loop UV sampling** + crown geodesic flood-fill — never average UVs across seams!, L/R legs, and all 5 fingers individually).
  3. Run topological edge-Laplacian smoothing (14–18 passes body/limbs, 2 light passes fingers, 3 passes neck seam), cap to **max 3 bones/vertex**, normalize to `1.0`.
- **Path B (Pre-Rigged UE4 / Game Character)**:
  1. Run [scripts/ue4_retarget_pipeline.py](./scripts/ue4_retarget_pipeline.py) (or equivalent retargeting): map standard UE4 bones directly to ValveBiped 56 bones, fold twist/slider bones into parent limbs, map `FACIAL_*` to `Head1`, and walk unknown accessory/hair/cloak/dog-tag vertex groups up the merged scene armature parent chain to the nearest mapped bone (`unweighted_fallback = 0`).
  2. Extract exact `M_mesh` joint positions from the main humanoid armature, apply shortest-arc swing + palm-roll & flat-foot alignment.
- **Zero-Rotation-Delta Proportion Trick (Both Paths)**:
  - Call `source_build_kit.build_zero_delta_rig(...)` + `source_build_kit.bake_lbs_mesh(...)` (or `ue4_retarget_pipeline.py`) to build `M_valve_custom` with **100% exact `m_anm.mdl` / `f_anm.mdl` local rotations (`rot_std`)** and custom segment lengths (`t_custom`), snapping `Pelvis.z` so lowest baked vertex sits at `Z = 0.000 HU`.
  - Visually stress-test 6+ true world-axis poses (rest front/side, arms overhead, weapon aim + curled fist, deep crouch, running stride, head turn) via `read_file` before finalizing.

---

## Stage 4: Collision Ragdoll, Hitboxes, C-Arms & StudioMDL Compilation

> **Use [scripts/source_build_kit.py](./scripts/source_build_kit.py) (Path A) or [scripts/ue4_retarget_pipeline.py](./scripts/ue4_retarget_pipeline.py) (Path B) for EVERY step below — do not hand-write SMD/QC serializers!**

1. **Strict Valve SMDs**: Export `<id>_reference.smd`, `anims/reference_{male,female}.smd`, and `anims/proportions_{male,female}.smd` via `write_mesh_smd` & `write_anim_smd` (always includes `<num_links>`).
2. **15-Solid Convex Ragdoll (`<id>_physics.smd`)**: Call `build_15_solid_physics_smd(...)` to build 15 shrunk (85–88%) re-convexified hulls (~34 tris each, exact `1 convex elements` per solid) paired with `VALVE_RAGDOLL_CONSTRAINTS` (14 `$jointconstrain` + 13 `$jointcollide` + `$jointmerge`).
3. **17 Custom Hitboxes (`<id>_hitboxes.qci`)**: Call `write_hitboxes_qci(...)` for tight local-space `$hbox` bounds (1.5–98.5th percentile) across hitgroups 1–7.
4. **First-Person C-Arms (`<id>_c_arms.smd`)**: Call `build_fitted_carms_smd(...)` to slice arm+glove+hand faces (`arm_weight >= 0.55`) and fit smoothly onto `c_arms_citizen.mdl`'s 43-bone skeleton (NO proportion trick).
5. **Compile All 4 MDLs** via `compile_qc_and_assert_phy(...)` (`studiomdl.exe -game "<garrysmod>" -nop4`, asserting `Collision model completed.` on all 3 body models):
   - `models/<subdir>/<id>_pm.mdl` (`m_anm.mdl` or `f_anm.mdl`)
   - `models/<subdir>/<id>_npc_friendly.mdl` (`humans/{male,female}_{shared,ss,gestures,postures}.mdl`)
   - `models/<subdir>/<id>_npc_hostile.mdl` (`combine_soldier_anims.mdl`, always paired with zero-delta `m_anm` bake!)
   - `models/<subdir>/<id>_c_arms.mdl` (`weapons/c_arms_animations.mdl`)
   - **Multi-Character / Parallel Swarm Safety**: Give each character an exclusive subdir `models/<pack>/<char_id>/` and `materials/models/<pack>/<char_id>/`. Move compiled files from `<garrysmod>/models/<pack>/<char_id>/` into `<addon>/models/<pack>/<char_id>/` and delete ONLY `<char_id>`'s staging dir (clean the parent `<pack>` dir only after all workers finish).

---

## Stage 5: Automated Friendly/Hostile NPC UI Icons & Lua Registration

**Never leave NPC UI icons missing or ask the user to screenshot them manually!**

1. **Auto-Render 512×512 Friendly & Hostile Spawnmenu Icons** via [scripts/render_npc_icons.py](./scripts/render_npc_icons.py):
   ```powershell
   & "<blender.exe>" --background --python "<skill>/scripts/render_npc_icons.py" -- `
     --blend "<path/to/rigged.blend>" `
     --out-dir "<addon>/materials/entities" `
     --npc-id "<id>"
   ```
   - Uses balanced 3-point SUN lighting (no white-face overexposure), hard alphatest clipping on hair/beard materials (zero faction backdrop bleed), and PID-isolated temp files for parallel safety.
   - Inspect both PNGs with `read_file`.
2. **Write SHARED `lua/autorun/<pack>_playermodels.lua` and `addon.json`** via `source_build_kit.write_shared_lua_and_addon_json(...)` (or the exact template in [references/valve-source-specs.md](./references/valve-source-specs.md)):
   - **CRITICAL**: Must run SHARED (both SERVER & CLIENT) — **NEVER** add `if SERVER then return end` or wrap registrations in `if CLIENT then`!
   - Register each Playermodel (`player_manager.AddValidModel`, `list.Set("PlayerOptionsModel", ...)`), C-Arms (`player_manager.AddValidHands`), Friendly NPC (`npc_citizen`, `citizentype = 4`), and Hostile NPC (`npc_combine_s`, `Numgrenades = 5`) with `IconOverride`.
   - Ignore raw source files/folders (`*.glb`, `*.fbx`, `*.blend`, `*.zip`, source folders) in `addon.json`.

---

## Stage 6: Verification & Optional APlayBox (模之屋) Export

1. **Mandatory Binary, VTF Alpha Health, Lua Realm & UI Audit**:
   ```powershell
   & "<blender_python.exe>" "<skill>/scripts/verify_gmod_addon.py" "<addon_dir>"
   ```
   Confirm **`Errors=0, Warnings=0`** — verifies every MDL, `.vvd`, `.vtx`, 15-solid `.phy` ragdoll, 56 bones, `proportions` flags `0x0c`, 4 IK chains, 17 hitboxes, `anim_attachment_RH` matrix, VMT/VTF headers, **VTF alpha distribution on `$alphatest` hair/beard materials (`nz_p75 >= 0.55, max >= 0.75`)**, **SHARED-realm Lua (no `if SERVER then return end`)**, and all 512×512 NPC UI icon PNGs.
2. **Optional Standalone Rigged / APlayBox (模之屋) Export**:
   Run [scripts/export_aplaybox_pmx.py](./scripts/export_aplaybox_pmx.py) to export meter-scale `.blend`/`.fbx`/`.glb` + 59-bone Japanese MMD `.pmx` + `< 200MB` `.zip` archives.
