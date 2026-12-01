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

## 2. Vertex, Triangle & Bone Limits

- **Max vertices per StudioMDL bodygroup**: `65,535` (remember UV seams split vertices in `.vvd`: a `40,000`-tri welded mesh produces `~48,000` `.vvd` vertices — safe headroom). Aim for **28,000–42,000 tris**.
- **Max bone weights per vertex**: **3** (`MAX_NUM_BONES_PER_VERT = 3`). Always prune to top-3 and normalize sum to `1.0` in Blender before exporting SMD so Blender previews match Source Engine identically.

---

## 3. Textures, VMT & Normal Maps

- **Normal Map Convention**: glTF/Blender normal maps are **OpenGL (`+Y` up)**. Valve Source `$bumpmap` expects **DirectX (`-Y` down)**. Always invert the Green channel (`ny = -(g * 2 - 1)`) and re-normalize `(nx, ny, nz)`.
- **PBR → Source Phong Mapping**:
  - Put `phong_mask = clamp((1 - roughness)^1.6 * 0.85 + metallic * 0.35, 0.08, 1.0)` into the **Alpha channel** of `*_n.tga` (`vtex.exe` automatically compiles non-constant alpha TGA to **DXT5**).
  - Put gloss exponent `R = clamp((1 - roughness)^2 * 0.85 + 0.05, 0.05, 0.95)`, metallic tint `G = clamp(metallic * 0.8, 0, 1)` into `*_e.tga` (`$phongexponenttexture`, **DXT1**).
  - Diffuse `*_d.tga` with opaque alpha (`1.0`) compiles to **DXT1**.
- **`vtex.exe` Compilation**:
  - Always pass `-nopause` so `vtex.exe` does not block waiting for a keypress.
  - Create an empty `.txt` sidecar alongside each `.tga` (**NEVER** set `"normal" "1"` in `.txt` on an already-baked normal map — that runs Sobel height-to-normal conversion and destroys the map!).
  - **UV / TGA Orientation**: Blender `TARGA_RAW` saves bottom-up (`top_down=False`); `vtex.exe` flips it to top-down VTF, while `studiomdl.exe` flips SMD `v → 1 - v` into `.vvd`. Therefore export Blender UVs `(u, v)` **as-is** to SMD without flipping `v`.

```vmt
"VertexLitGeneric"
{
	"$basetexture" "models/<id>/<mat>_d"
	"$bumpmap" "models/<id>/<mat>_n"
	"$phongexponenttexture" "models/<id>/<mat>_e"
	"$model" "1"
	"$halflambert" "1"
	"$phong" "1"
	"$phongboost" "1.2"
	"$phongfresnelranges" "[0.15 0.5 1.0]"
	"$phongalbedotint" "1"
	"$rimlight" "1"
	"$rimlightexponent" "8"
	"$rimlightboost" "0.35"
}
```

---

## 4. Zero-Rotation-Delta Proportion Trick (`.qc`)

Non-standard proportions (bulky, short, stylized, anime) get squashed/stretched by `m_anm.mdl` / `male_shared.mdl` / `combine_soldier_anims.mdl` unless you use the Proportion Trick.

**Zero-Rotation-Delta Method (guarantees zero twisted limbs or inverted joints)**:
1. Extract the exact 56 `ValveBiped.Bip01_*` local `(pos, rot)` from GMod's `models/m_anm.mdl` (`scripts/vpk_mdl_utils.py`).
2. Place `M_mesh` joints dead-center inside the sculpted mesh; orient each bone via shortest-arc swing `q_swing = v_x.rotation_difference(mesh_dir)` applied to Valve's world rotation (`m_rot = q_swing @ v_rot`) so zero roll is introduced.
3. Weight the mesh in `M_mesh`.
4. Construct `M_valve_custom` with **100% exact `m_anm.mdl` local rotations (`rot_std`)** and custom bone lengths/offsets (`t_custom`). Adjust `Pelvis.z` so `Foot.z` matches original ground contact (`Z = 0`).
5. Deform & bake the mesh via LBS from `M_mesh → M_valve_custom` and export as `<id>_reference.smd`.
6. Export `anims/reference_male.smd` (`t_std`, `rot_std`) and `anims/proportions.smd` (`t_custom`, `rot_std`). Every bone has `Δq = Identity` and exact `Δt = t_custom - t_std`!

```qc
$ikchain "rhand" "ValveBiped.Bip01_R_Hand" knee 0.707 0.707 0
$ikchain "lhand" "ValveBiped.Bip01_L_Hand" knee 0.707 0.707 0
$ikchain "rfoot" "ValveBiped.Bip01_R_Foot" knee 0.707 -0.707 0
$ikchain "lfoot" "ValveBiped.Bip01_L_Foot" knee 0.707 -0.707 0
$ikautoplaylock "rfoot" 1.0 0.1
$ikautoplaylock "lfoot" 1.0 0.1

$sequence "reference" "anims/reference_male.smd" fps 1
$animation "a_proportions" "anims/proportions.smd" subtract "reference" 0
$sequence "proportions" "a_proportions" predelta autoplay
$sequence "ragdoll" { "anims/proportions.smd" activity "ACT_DIERAGDOLL" 1 fadein 0.2 fadeout 0.2 fps 30 }
```

---

## 5. Model Variants & `$includemodel` Matrix

Compile **4 separate `.mdl` files** from shared SMDs so player/citizen/combine activities never conflict:

| Model | `$includemodel` | Purpose |
|---|---|---|
| `<id>_pm.mdl` | `"m_anm.mdl"` (do NOT include nonexistent `m_gst/m_pst/m_shd/m_ss`!) | Playermodel (`player_manager.AddValidModel`) |
| `<id>_npc_friendly.mdl` | `"humans/male_shared.mdl"`, `"humans/male_ss.mdl"`, `"humans/male_gestures.mdl"`, `"humans/male_postures.mdl"` | Friendly NPC (`npc_citizen`, `citizentype = 4`, `SquadName = "resistance"`) |
| `<id>_npc_hostile.mdl` | `"combine_soldier_anims.mdl"` | Hostile NPC (`npc_combine_s`, `SquadName = "overwatch"`, `Numgrenades = 5`) |
| `<id>_c_arms.mdl` | `"weapons/c_arms_animations.mdl"` | First-person C-Arms (arms/hands fitted to exact `c_arms_citizen.mdl` bone positions — NO proportion trick!) |

### Required Attachments (on all 3 body models)
```qc
$attachment "eyes" "ValveBiped.Bip01_Head1" 4.2 -4.8 0 rotate 0 -80.1 -90
$attachment "mouth" "ValveBiped.Bip01_Head1" 1.2 -5.8 0 rotate 0 -80 -90
$attachment "chest" "ValveBiped.Bip01_Spine2" 5 4 0 rotate 0 90 90
$attachment "forward" "ValveBiped.forward" 0 0 0 rotate 0 0 0
$attachment "anim_attachment_RH" "ValveBiped.Anim_Attachment_RH" 0 0 0 rotate -90 -90 0
$attachment "anim_attachment_LH" "ValveBiped.Anim_Attachment_LH" 0 0 0 rotate -90 -90 0
$attachment "anim_attachment_head" "ValveBiped.Bip01_Head1" 0 0 0 rotate -90 -90 0
$attachment "lefthand" "ValveBiped.Bip01_L_Hand" 0 0 0 rotate 0 0 0
$attachment "zipline" "ValveBiped.Bip01_Spine4" 3 -4 0 rotate 0 0 0
$attachment "beam_damage" "ValveBiped.Bip01_Spine2" 0 0 0 rotate 0 0 0
```
- `anim_attachment_RH` with `rotate -90 -90 0` matches Valve `male_07.mdl`'s 3×3 matrix `r0=(0,1,0), r1=(0,0,1), r2=(1,0,0)` to `0.00000`.
- `lefthand` is required for `npc_combine_s` frag grenade throws.

---

## 6. 15-Solid Ragdoll Physics (`.phy`)

Standard Valve humanoid ragdoll solids (`male_07.phy`):
`Pelvis`, `Spine2`, `Head1`, `L/R_UpperArm`, `L/R_Forearm`, `L/R_Hand`, `L/R_Thigh`, `L/R_Calf`, `L/R_Foot`.
- Shrink each bone's vertex cluster 84–92% toward its centroid before `bmesh.ops.convex_hull` so adjacent hulls have clean joint clearance and never explode on spawn.
- Simplify each hull to ~32–40 triangles and re-run `convex_hull` to guarantee 100% mathematical convexity (`1 convex elements` per bone in `StudioMDL`).
- Use Valve's 14 exact `$jointconstrain` limits + `$jointcollide` pairs + `$jointmerge "ValveBiped.Bip01_Pelvis" "ValveBiped.Bip01_Spine1"`.

---

## 7. NPC Spawnmenu UI Icons & Lua Registration

- Sandbox `npcs.lua` resolves NPC icons via:
  `material = ent.IconOverride or "entities/" .. ent.SpawnName .. ".png"`
- Place **512×512 power-of-two PNGs** at:
  - `materials/entities/npc_<id>_friendly.png`
  - `materials/entities/npc_<id>_hostile.png`
- Set `citizentype = 4` (`CT_UNIQUE`) on `npc_citizen` — **critical**, otherwise GMod replaces your custom model with a random HL2 citizen!
- Register playermodel with BOTH `player_manager.AddValidModel` AND `list.Set("PlayerOptionsModel", ...)` plus `player_manager.AddValidHands`.
