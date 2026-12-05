# Garry's Mod Source Engine Hard Specifications

Verified directly against Garry's Mod VPK binaries (`garrysmod_dir.vpk`, `hl2_misc_dir.vpk`, `StudioMDL.exe`, `vtex.exe`).

---

## 1. Coordinate Systems & Scale

| Pipeline Stage | Forward | Up | Char Left | Height |
|---|---|---|---|---|
| Blender / glTF import | `-Y` | `+Z` | `+X` | Varies (normalize!) |
| Source SMD & `.vvd` (unrotated) | `-Y` | `+Z` | `+X` | **~70 Hammer Units** (eyes `Z ≈ 64–65 HU`, feet at `Z = 0`) |
| GMod C-Arms (`c_arms_citizen.mdl`) | `-Y` | `+Z` | `+X` | `Spine4` at `(0, 0, 0)`, arms span `X[-26.3, +26.3]`, `Z[-24.4, +2.0]` |
| Standard 3D (Blend/FBX/GLB) | `-Y` (GLB `+Z`) | `+Z` (GLB `+Y`) | `+X` | `~1.77 m` (`HU × 0.0254`) |
| MMD PMX 2.0 | `-Z` | `+Y` | `+X` | `~22.1` MMD units (`1 MMD unit = 0.08 m`, `HU × 0.3175`) |

- **Playermodel Eye Height**: GMod default player eye camera is `Z = 64 HU`. Targeting total character height `70 HU` puts eyes around `64–65 HU` so first-person camera matches natively without Lua `SetViewOffset` hacks.

---

## 2. Vertex, Triangle, Material & Bone Limits

- **Max vertices per StudioMDL bodygroup**: `65,535` (UV seams and material splits multiply `.vvd` vertices: keep total estimated `.vvd` vertices **< 55,000** for safe headroom; for unrigged sculpts target **28,000–42,000 tris**).
- **Max materials per MDL**: **32** (`MAXSTUDIOSKINS = 32`). Keep short lowercase ASCII material names (`<char_id>_<idx>_<tag>`).
- **Max bone weights per vertex**: **3** (`MAX_NUM_BONES_PER_VERT = 3`). Always prune to top-3 and normalize sum to `1.0` before exporting SMD.

---

## 3. Textures, VMT & Normal Maps

- **Normal Map Convention (OpenGL vs DirectX BC5)**:
  - Valve Source `$bumpmap` expects **DirectX (`-Y` down)**.
  - **glTF / Blender baked normal maps** are OpenGL (`+Y` up) → **invert Green channel** (`ny = -(g * 2 - 1)`).
  - **Unreal Engine / game-extracted `_N` / `_NR` normal maps** (detectable when Blender's node tree already contains an `Invert Color` node on Green) are **ALREADY DirectX BC5 (`-Y` down, RG-only)** → **DO NOT invert Green again!** Keep `ny = g * 2 - 1` and reconstruct `nz = sqrt(max(0, 1 - nx² - ny²))`.
- **PBR → Source Phong Mapping**:
  - Put `phong_mask = clamp((1 - roughness)^1.6 * 0.85 + metallic * 0.35, 0.08, 1.0)` into the **Alpha channel** of `*_n.tga` (`vtex.exe` compiles non-constant alpha TGA to **DXT5**).
  - Put gloss exponent `R = clamp((1 - roughness)^2 * 0.85 + 0.05, 0.05, 0.95)`, metallic tint `G = clamp(metallic * 0.8, 0, 1)` into `*_e.tga` (`$phongexponenttexture`, **DXT1**).
  - Opaque diffuse `*_d.tga` (alpha `1.0`) compiles to **DXT1**; hair/beard/eyelash/glass `*_d.tga` with alpha channel compiles to **DXT5**.
  - Resolution cap: `2048×2048` for single-atlas characters; preserve native POT `<= 1024×1024` for multi-material characters (never upscale 256px/512px textures to 2K).
- **`vtex.exe` Compilation**:
  - Always pass `-nopause`.
  - Create an empty `.txt` sidecar alongside each `.tga` (**NEVER** set `"normal" "1"` on an already-baked normal map).
  - **UV / TGA Orientation**: Bottom-up uncompressed 32-bit BGRA TGA → `vtex.exe` flips to top-down VTF, while `studiomdl.exe` flips SMD `v → 1 - v` into `.vvd`. Export Blender UVs `(u, v)` **as-is** to SMD without flipping `v`.

### Standard Opaque VMT
```vmt
"VertexLitGeneric"
{
	"$basetexture" "models/<subdir>/<mat>_d"
	"$bumpmap" "models/<subdir>/<mat>_n"
	"$phongexponenttexture" "models/<subdir>/<mat>_e"
	"$model" "1"
	"$halflambert" "1"
	"$phong" "1"
	"$phongboost" "1.0"
	"$phongfresnelranges" "[0.15 0.5 1.0]"
	"$phongalbedotint" "1"
	"$rimlight" "1"
	"$rimlightexponent" "8"
	"$rimlightboost" "0.30"
}
```

### Hair / Beard / Eyelash VMT (`$alphatest` — avoids Z-sorting bugs)
```vmt
"VertexLitGeneric"
{
	"$basetexture" "models/<subdir>/<mat>_d"
	"$bumpmap" "models/<subdir>/<mat>_n"
	"$phongexponenttexture" "models/<subdir>/<mat>_e"
	"$model" "1"
	"$halflambert" "1"
	"$phong" "1"
	"$phongboost" "0.85"
	"$phongfresnelranges" "[0.15 0.5 1.0]"
	"$phongalbedotint" "1"
	"$rimlight" "1"
	"$rimlightexponent" "8"
	"$rimlightboost" "0.25"
	"$alphatest" "1"
	"$alphatestreference" "0.35"
	"$allowalphatocoverage" "1"
	"$nocull" "1"
}
```
> **CRITICAL**: `$allowalphatocoverage "1"` requires strand cores in `*_d.vtf` Alpha to reach `~0.9–1.0` (`nz_p75 >= 0.55`, `max >= 0.75`). If alpha peaks around `0.2–0.4`, MSAA Alpha-To-Coverage renders the hair as a see-through ghost veil!

### Tinted Glass Lens VMT (`$translucent` — lenses ONLY, never opaque frames!)
```vmt
"VertexLitGeneric"
{
	"$basetexture" "models/<subdir>/<mat>_d"
	"$bumpmap" "models/<subdir>/<mat>_n"
	"$phongexponenttexture" "models/<subdir>/<mat>_e"
	"$model" "1"
	"$translucent" "1"
	"$nocull" "1"
	"$phong" "1"
	"$phongboost" "2.0"
	"$phongfresnelranges" "[0.4 0.8 1.0]"
}
```
> Include `$mostlyopaque` in the `.qc` whenever a character uses `$translucent` glass lenses so opaque body parts sort cleanly behind lenses.

---

## 4. Zero-Rotation-Delta Proportion Trick (`.qc`)

**Zero-Rotation-Delta Method (guarantees zero twisted limbs or inverted joints)**:
1. Extract exact 56 `ValveBiped.Bip01_*` local `(pos, rot)` from `models/m_anm.mdl` (male) and `models/f_anm.mdl` (female) via `scripts/vpk_mdl_utils.py`.
2. Place `M_mesh` joints dead-center inside the mesh (or directly from UE4 armature joints); orient each bone via shortest-arc swing `q_swing = v_x.rotation_difference(mesh_dir)` applied to Valve's world rotation (`m_rot = q_swing @ v_rot`), aligning palm roll and flat-foot pitch.
3. Construct `M_valve_custom` with **100% exact reference local rotations (`rot_std`)** and custom bone lengths/offsets (`t_custom`). Snap `Pelvis.z` so lowest baked vertex rests at exact `Z = 0.000 HU`.
4. Deform & bake the mesh via LBS from `M_mesh → M_valve_custom` and export as `<id>_reference.smd`.
5. Export `anims/reference.smd` (`t_std`, `rot_std`) and `anims/proportions.smd` (`t_custom`, `rot_std`). Every bone has `Δq = Identity` and exact `Δt = t_custom - t_std`.

```qc
$ikchain "rhand" "ValveBiped.Bip01_R_Hand" knee 0.707 0.707 0
$ikchain "lhand" "ValveBiped.Bip01_L_Hand" knee 0.707 0.707 0
$ikchain "rfoot" "ValveBiped.Bip01_R_Foot" knee 0.707 -0.707 0
$ikchain "lfoot" "ValveBiped.Bip01_L_Foot" knee 0.707 -0.707 0
$ikautoplaylock "rfoot" 1.0 0.1
$ikautoplaylock "lfoot" 1.0 0.1

$sequence "reference" "anims/reference_male.smd" fps 1
$animation "a_proportions" "anims/proportions_male.smd" subtract "reference" 0
$sequence "proportions" "a_proportions" predelta autoplay
$sequence "ragdoll" { "anims/proportions_male.smd" activity "ACT_DIERAGDOLL" 1 fadein 0.2 fadeout 0.2 fps 30 }
```

---

## 5. Male vs Female Dual-Skeleton `$includemodel` Matrix

Binary comparison of GMod VPK skeletons proves:
- `m_anm.mdl` ↔ `humans/male_shared.mdl` ↔ `combine_soldier_anims.mdl`: **0 rotation diffs, 0 position diffs**.
- `f_anm.mdl` ↔ `humans/female_shared.mdl`: **0 rotation diffs, 0 position diffs**.
- `m_anm.mdl` vs `f_anm.mdl`: **52 bone rotation diffs**!

Therefore, **female characters MUST use a dual-bake** (takes <1s from the same skin weights): `f_anm` zero-delta bake for Playermodel & Friendly NPC, and `m_anm` zero-delta bake for Hostile Combine NPC!

| Model | Male `$includemodel` (Rig) | Female `$includemodel` (Rig) | Purpose |
|---|---|---|---|
| `<id>_pm.mdl` | `"m_anm.mdl"` (`m_anm`) | `"f_anm.mdl"` (`f_anm`) | Playermodel (`player_manager.AddValidModel`) |
| `<id>_npc_friendly.mdl` | `"humans/male_shared.mdl"`, `male_ss`, `male_gestures`, `male_postures` (`m_anm`) | `"humans/female_shared.mdl"`, `female_ss`, `female_gestures`, `female_postures` (`f_anm`) | Friendly NPC (`npc_citizen`, `citizentype = 4`) |
| `<id>_npc_hostile.mdl` | `"combine_soldier_anims.mdl"` (`m_anm`) | `"combine_soldier_anims.mdl"` (**`m_anm`**!) | Hostile NPC (`npc_combine_s`, `Numgrenades = 5`) |
| `<id>_c_arms.mdl` | `"weapons/c_arms_animations.mdl"` (`c_arms_citizen`) | `"weapons/c_arms_animations.mdl"` (`c_arms_citizen`) | First-person C-Arms (NO proportion trick!) |

### Required Attachments (on all 3 body models)
```qc
$attachment "eyes" "ValveBiped.Bip01_Head1" 3.8 -3.0 0 rotate 0 -80.1 -90
$attachment "mouth" "ValveBiped.Bip01_Head1" 1.2 -5.0 0 rotate 0 -80 -90
$attachment "chest" "ValveBiped.Bip01_Spine2" 5 4 0 rotate 0 90 90
$attachment "forward" "ValveBiped.forward" 0 0 0 rotate 0 0 0
$attachment "anim_attachment_RH" "ValveBiped.Anim_Attachment_RH" 0 0 0 rotate -90 -90 0
$attachment "anim_attachment_LH" "ValveBiped.Anim_Attachment_LH" 0 0 0 rotate -90 -90 0
$attachment "anim_attachment_head" "ValveBiped.Bip01_Head1" 0 0 0 rotate -90 -90 0
$attachment "lefthand" "ValveBiped.Bip01_L_Hand" 0 0 0 rotate 0 0 0
$attachment "zipline" "ValveBiped.Bip01_Spine4" 3 -4 0 rotate 0 0 0
$attachment "beam_damage" "ValveBiped.Bip01_Spine2" 0 0 0 rotate 0 0 0
```
- `anim_attachment_RH` with `rotate -90 -90 0` matches Valve `male_07.mdl` & `female_01.mdl` (`r0=(0,1,0), r1=(0,0,1), r2=(1,0,0)`) to `0.00000`.
- `lefthand` is required for `npc_combine_s` frag grenade throws.

---

## 6. UE4 Mannequin → ValveBiped Direct Bone Mapping

| UE4 Bone(s) | ValveBiped Target |
|---|---|
| `pelvis`, `pendant_Jnt*`, waist accessories | `ValveBiped.Bip01_Pelvis` |
| `spine_01` / `spine_02` / `spine_03` / `ribcage` | `Spine` / `Spine1` / `Spine2` / `Spine4` |
| `neck_01` | `ValveBiped.Bip01_Neck1` |
| `head`, `FACIAL_*`, `Hair_*`, `glasses_skeleton`, sockets | `ValveBiped.Bip01_Head1` |
| `clavicle_l/r`, `upperarm_l/r` (+ `upperarm_twist_*`, `*_middleSlider*`) | `L/R_Clavicle`, `L/R_UpperArm` |
| `lowerarm_l/r` (+ `lowerarm_twist_*`, `*_middleSlider*`) | `L/R_Forearm` |
| `hand_l/r` (+ `hand_*_middleSlider*`) | `L/R_Hand` |
| `thumb/index/middle/ring/pinky_01..03_l/r` | `L/R_Finger0..4`, `N1`, `N2` |
| `thigh_l/r` (+ `thigh_twist_*`), `calf_l/r`, `foot_l/r`, `ball_l/r` | `L/R_Thigh`, `L/R_Calf`, `L/R_Foot`, `L/R_Toe0` |
| Any unknown custom bone (`Cloak_*`, `Physics_Dog_Jnt_*`, `Chest_Jnt_*`) | Walk merged armature `bone -> parent` chain to nearest mapped bone |

---

## 7. Exact Valve SMD Format (Mesh, Animation & Physics Hulls)

> **NEVER guess or invent SMD line layouts!** Use `scripts/source_build_kit.py` (`write_anim_smd`, `write_mesh_smd`, `build_15_solid_physics_smd`).

Every vertex line inside `triangles` MUST follow Valve's exact 10+ field syntax — **ALWAYS including `<num_links>`**:

```text
<parent_bone_idx> <x> <y> <z> <nx> <ny> <nz> <u> <v> <num_links> <bone_0> <weight_0> [<bone_1> <weight_1> ...]
```

- **Skinned Mesh Triangle Vertex Example (2 weights)**:
  ```text
  material_name
  14 2.134000 -1.045000 52.310000 0.000000 -0.998000 0.063000 0.412500 0.731200 2 14 0.750000 15 0.250000
  ```
- **Physics Ragdoll Hull Triangle Vertex Example (1 weight = solid's bone index)**:
  ```text
  phys
  10 -4.120000 -2.350000 41.200000 -0.577350 -0.577350 0.577350 0.000000 0.000000 1 10 1.000000
  ```
- **Fatal Failure Modes when `<num_links>` is omitted or columns are swapped**:
  - Writing `<bone> <weight> <x> <y> <z> ...` or omitting `<num_links>` causes StudioMDL to read the first bone ID as `<num_links>` (when bone ID ≥ 5, StudioMDL crashes with `EXCEPTION_ACCESS_VIOLATION`!).
  - Writing `<x> <y> <z> <bone> 1.0` in a physics SMD causes StudioMDL to discard every triangle and produce `collision 0 bytes` (no `.phy` file!).

---

## 8. 15-Solid Ragdoll Physics (`.phy`) — Exact Complete `$collisionjoints` QC Block

- **15 Valve humanoid ragdoll solids**: `Pelvis`, `Spine2`, `Head1`, `L/R_UpperArm`, `L/R_Forearm`, `L/R_Hand`, `L/R_Thigh`, `L/R_Calf`, `L/R_Foot`.
- Shrink clusters 85–88% (trimming outer 2% skirt/coat-tail outliers on `Pelvis`/`Thigh`), simplify to ~34 tris, re-convexify (`1 convex elements` per bone in StudioMDL), and paste Valve's exact 14 `$jointconstrain` + 13 `$jointcollide` + `$jointmerge` block:

```qc
$collisionjoints "<id>_physics.smd"
{
	$mass 70.0
	$inertia 10.00
	$damping 0.01
	$rotdamping 1.50
	$rootbone "ValveBiped.Bip01_Pelvis"
	$jointmerge "ValveBiped.Bip01_Pelvis" "ValveBiped.Bip01_Spine1"

	$jointconstrain "ValveBiped.Bip01_Spine2" x limit -48 48 0
	$jointconstrain "ValveBiped.Bip01_Spine2" y limit -25 25 0
	$jointconstrain "ValveBiped.Bip01_Spine2" z limit -25 50 0

	$jointconstrain "ValveBiped.Bip01_R_UpperArm" x limit -39 39 0
	$jointconstrain "ValveBiped.Bip01_R_UpperArm" y limit -79 95 0
	$jointconstrain "ValveBiped.Bip01_R_UpperArm" z limit -93 23 0

	$jointconstrain "ValveBiped.Bip01_L_UpperArm" x limit -30 30 0
	$jointconstrain "ValveBiped.Bip01_L_UpperArm" y limit -95 84 0
	$jointconstrain "ValveBiped.Bip01_L_UpperArm" z limit -86 26 0

	$jointconstrain "ValveBiped.Bip01_L_Forearm" x limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_L_Forearm" y limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_L_Forearm" z limit -149 4 0

	$jointconstrain "ValveBiped.Bip01_L_Hand" x limit -37 37 0
	$jointconstrain "ValveBiped.Bip01_L_Hand" y limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_L_Hand" z limit -57 59 0

	$jointconstrain "ValveBiped.Bip01_R_Forearm" x limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_R_Forearm" y limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_R_Forearm" z limit -149 4 0

	$jointconstrain "ValveBiped.Bip01_R_Hand" x limit -60 60 0
	$jointconstrain "ValveBiped.Bip01_R_Hand" y limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_R_Hand" z limit -57 70 0

	$jointconstrain "ValveBiped.Bip01_R_Thigh" x limit -12 12 0
	$jointconstrain "ValveBiped.Bip01_R_Thigh" y limit -8 75 0
	$jointconstrain "ValveBiped.Bip01_R_Thigh" z limit -97 32 0

	$jointconstrain "ValveBiped.Bip01_R_Calf" x limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_R_Calf" y limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_R_Calf" z limit -12 126 0

	$jointconstrain "ValveBiped.Bip01_Head1" x limit -20 20 0
	$jointconstrain "ValveBiped.Bip01_Head1" y limit -25 25 0
	$jointconstrain "ValveBiped.Bip01_Head1" z limit -13 30 0

	$jointconstrain "ValveBiped.Bip01_L_Thigh" x limit -12 12 0
	$jointconstrain "ValveBiped.Bip01_L_Thigh" y limit -73 6 0
	$jointconstrain "ValveBiped.Bip01_L_Thigh" z limit -93 30 0

	$jointconstrain "ValveBiped.Bip01_L_Calf" x limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_L_Calf" y limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_L_Calf" z limit -8 126 0

	$jointconstrain "ValveBiped.Bip01_L_Foot" x limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_L_Foot" y limit -19 19 0
	$jointconstrain "ValveBiped.Bip01_L_Foot" z limit -15 35 0

	$jointconstrain "ValveBiped.Bip01_R_Foot" x limit 0 0 0
	$jointconstrain "ValveBiped.Bip01_R_Foot" y limit -25 6 0
	$jointconstrain "ValveBiped.Bip01_R_Foot" z limit -15 35 0

	$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_R_Thigh"
	$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_L_Thigh"
	$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_R_Thigh"
	$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_L_Thigh"
	$jointcollide "ValveBiped.Bip01_R_Foot" "ValveBiped.Bip01_L_Calf"
	$jointcollide "ValveBiped.Bip01_L_Foot" "ValveBiped.Bip01_R_Calf"
	$jointcollide "ValveBiped.Bip01_L_Foot" "ValveBiped.Bip01_R_Foot"
	$jointcollide "ValveBiped.Bip01_R_Calf" "ValveBiped.Bip01_L_Calf"
	$jointcollide "ValveBiped.Bip01_R_Thigh" "ValveBiped.Bip01_L_Thigh"
	$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_Spine2"
	$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_Spine2"
	$jointcollide "ValveBiped.Bip01_R_Forearm" "ValveBiped.Bip01_Pelvis"
	$jointcollide "ValveBiped.Bip01_L_Forearm" "ValveBiped.Bip01_Pelvis"
}
```

---

## 9. Copy-Paste SHARED `lua/autorun/<id>_playermodel.lua` Template

> **CRITICAL REALM RULE**: `lua/autorun/<id>_playermodel.lua` **MUST execute on BOTH `SERVER` and `CLIENT` (SHARED)**!
> **NEVER** add `if SERVER then return end`, `if not CLIENT then return end`, or wrap `player_manager.AddValidModel` / `list.Set("NPC", ...)` inside `if CLIENT then` — doing so makes the server unaware of the model/NPC, breaking playermodel switching and causing GMod's `"Failed to create an entity. Server likely hit the entity limit."` error when spawning NPCs!

```lua
-- Must run SHARED (both SERVER and CLIENT) — NO `if SERVER then return end`!
player_manager.AddValidModel( "<DisplayName>", "models/<subdir>/<id>_pm.mdl" )
list.Set( "PlayerOptionsModel", "<DisplayName>", "models/<subdir>/<id>_pm.mdl" )
player_manager.AddValidHands( "<DisplayName>", "models/<subdir>/<id>_c_arms.mdl", 0, "00000000" )

local Category = "<CategoryName>"

list.Set( "NPC", "npc_<id>_friendly", {
	Name = "<DisplayName> (Friendly)",
	Class = "npc_citizen",
	Model = "models/<subdir>/<id>_npc_friendly.mdl",
	Health = "100",
	Category = Category,
	IconOverride = "entities/npc_<id>_friendly.png",
	KeyValues = {
		citizentype = 4,
		SquadName = "resistance"
	},
	Weapons = {
		"weapon_pistol",
		"weapon_smg1",
		"weapon_ar2",
		"weapon_shotgun",
		"weapon_rpg"
	}
} )

list.Set( "NPC", "npc_<id>_hostile", {
	Name = "<DisplayName> (Hostile)",
	Class = "npc_combine_s",
	Model = "models/<subdir>/<id>_npc_hostile.mdl",
	Health = "100",
	Category = Category,
	IconOverride = "entities/npc_<id>_hostile.png",
	KeyValues = {
		SquadName = "overwatch",
		Numgrenades = 5
	},
	Weapons = {
		"weapon_smg1",
		"weapon_ar2",
		"weapon_shotgun"
	}
} )
```

- **NPC Spawnmenu Icons**: 512×512 power-of-two PNGs at `materials/entities/npc_<id>_friendly.png` and `npc_<id>_hostile.png` referenced via `IconOverride`.
- Always set `citizentype = 4` (`CT_UNIQUE`) on `npc_citizen` so GMod does not override the custom model with a random Half-Life 2 citizen model.
