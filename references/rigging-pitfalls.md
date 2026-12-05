# Rigging, Material, Compilation & Export Pitfalls

Battle-tested failure modes caught across unrigged sculpts, stylized anime characters, and multi-material UE4 tactical game characters — and their exact fixes.

---

## 1. Mesh Topology, Decimation & Dirty Game Scenes

- **Unwelded glTF / AI-sculpt seams**: Exported `.glb` meshes often split vertices along every UV/normal edge (hundreds of thousands of boundary edges). Always run `bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0001)` BEFORE decimating or weight smoothing — Blender stores UVs on Loops, so welding preserves UVs cleanly.
- **Decimate `vertex_group` trap**: Using `invert_vertex_group=True` with `weight=1.0` freezes the protected region at 0% decimation and crushes the rest of the body. Use **uniform Collapse Decimate** (`use_collapse_triangulate=True`) instead. On multi-mesh game assets, only decimate if estimated `.vvd` vertices exceed `55,000`, and exclude face/eyes/gloves meshes.
- **Stale VertexGroup reference**: `bpy.ops.object.modifier_apply` invalidates Python `VertexGroup` references; use `obj.vertex_groups.clear()` instead of removing individually.
- **Side-by-side duplicates, overlapping toggles & loose props in game `.blend` files**:
  - Extracted lobby `.blend` files often place multiple variants side-by-side in world `X` (e.g., masked vs unmasked copies at `x=0` and `x=3.19`), stack overlapping `Hoody_ON` + `Hoody_OFF` meshes, or include floating weapons (`WP_*`). Always inspect world `X` clusters, filter to one clean cluster (`--x-cluster-target`), and regex-exclude overlapping toggles and loose props (`--exclude-meshes`).
- **Multi-armature trap**: Extracted game `.blend` scenes often have separate armatures per part (`Glasses.ao` with 2 bones at eye height, `Hoody.ao` shifted in Z, `Cloak.ao` with cloak bones). Always pick the **main humanoid armature** (must contain `pelvis` + `foot_l/r` + `hand_l/r`) for core joint positions, and build a **merged `bone -> parent` table across ALL cluster armatures** so part-specific custom bones (`Cloak_*`, `Physics_Dog_Jnt_*`, `Hair_*`) resolve cleanly to their ValveBiped parent!
- **Multiple UV maps**: Game meshes often have `UV_SINGLE` + `EXTRAUVS0` (lightmap/detail UVs). Always read `me.uv_layers[0]` (`UV_SINGLE`), never `uv_layers.active` blindly.

---

## 2. Weight Painting & Deformation Traps

- **Why Blender Bone Heat fails on bulky/watertight sculpts**: Small air gaps between arms/ribs, inner thighs, or fingers cause heat diffusion to bleed across air gaps or fail on tiny non-manifold edges.
- **Proven solution for unrigged sculpts — Anatomical Region Isolation + Topological Edge Laplacian Smoothing**:
  1. Strictly isolate regions before capsule weighting:
     - **Arms vs Torso**: Separate strictly at the armpit plane; NEVER allow `L/R_UpperArm` weights on the torso flank/ribs, or raising arms overhead creates bat-wings and rib spikes.
     - **Skirt / Coat-Tails vs Thighs**: For flared short skirts, keep bare legs strictly `L` (`X >= 0`) vs `R` (`X < 0`), and smoothly blend the flared skirt hem across `|X| < 2.5` between `Pelvis + L_Thigh + R_Thigh` (~70–80% thigh on outer panels, ~35–45% pelvis at center) so thighs never clip through the skirt during crouch/run and the center pleat never tears.
     - **Hanging Hair vs Upturned Collar (UV-Seam Trap!)**: When using BaseColor pixels to separate white hair strands from a colored jacket collar or gold shoulder trim, **NEVER average loop UVs per vertex (`uv_avg`)** — averaging two UVs on opposite sides of a UV seam lands on a random atlas pixel! Evaluate RGB **per-loop**, and run a **geodesic flood-fill from the crown of the head (`Z > 61.5 HU`)** stopping cleanly at collar/trim pixels so zero stray shoulder vertices ever attach to `Head1`.
     - **Flat Shoe Ground Contact**: Match your `M_mesh` `Foot → Toe0` slope to the reference Valve skeleton (`f_anm` / `m_anm`) so shoes don't pitch toes upward in rest pose, and snap `Pelvis.z` by `-min(baked_v[:, 2])` so soles sit at exact `Z = 0.000 HU`.
     - **5 Fingers Isolation**: Assign each finger vertex exclusively to its OWN 3-bone chain (`Hand + FingerN/N1/N2`) and limit finger smoothing to **2 light passes** (vs 16–18 passes on body/limbs).
  2. Smooth weights ONLY along connected mesh edges (`adj[vi]`) with explicit region barriers, then cap to **max 3 bones/vertex** and normalize to `1.0`.
- **Verify with true world-axis poses**: ValveBiped local axes are rotated relative to world space; convert world-axis test angles via `R_rest.inverted() @ world_axis`. Remember right-hand rule when facing `-Y`: forward thigh/arm raise is around **`-X`** (`(-1, 0, 0)`), backward knee flex is around **`+X`** (`(1, 0, 0)`).

---

## 3. Multi-Material PBR, DirectX Normals & Hair/Glass Alpha Traps

- **Double-inverting DirectX Normal Maps**: glTF normal maps are OpenGL (`+Y` up) and require inverting Green for Source. However, **Unreal Engine / extracted game `_N` / `_NR` maps are ALREADY DirectX BC5 (`-Y` down, RG-only)** (detectable because Blender's node tree already contains an `Invert Color` node on Green!). Do NOT invert Green a second time, and always reconstruct `nz = sqrt(max(0, 1 - nx² - ny²))`.
- **Hair / Beard Translucent "Ghost Veil" Bug (`_HSR.Color` vs `_HSR.Alpha`)**:
  - In UE4 hair textures (`*_HSR.png`), **`Alpha`** is the crisp `0..1` opacity mask (`p90 ≈ 0.95–1.0`), while **`RGB` (`Color`)** is a dark strand-ID/height/root-gradient map (`p90 ≈ 0.3–0.5`).
  - If a `.blend` accidentally wires `_HSR.Color` into `BSDF.Alpha`, the exported `_d.vtf` has peak alpha `~0.2–0.4`. Combined with `"$allowalphatocoverage" "1"`, Source Engine's MSAA renders the hair as **see-through grey mist exposing a bald scalp**!
  - **Fix**: Always prefer `_HSR.Alpha` when `_HSR` has real varying alpha (`p90 >= 0.70, min < 0.1`), lift mid-alpha gently (`alpha ** 0.85`), use the real `_D` strand diffuse if present, and let `verify_gmod_addon.py` flag any `$alphatest` VTF whose `p90 < 0.70`.
- **Opaque Glasses Frame vs Translucent Lenses**: Never apply `"$translucent" "1"` purely by checking `"glass"` in the material name — opaque frames (e.g. `Glasses_01_Lobby`) will Z-sort inside-out! Only enable `$translucent` when `Transmission > 0.1` or actual alpha `< 0.92`.
- **Darkened Skin / Unlinked `MIX_RGB` & Metallic**: Extracted UE4 skin materials often leave `MIX_RGB.Color2` unlinked (defaulting to grey `0.5`, darkening arms/face if multiplied!) and wire cavity/SSS masks (`_MA.R`) into `Metallic`. Ignore unlinked `Color2` Multiply sockets and clamp `Metallic = 0` on head/skin/organic materials.
- **NPC Icon Backdrop Bleed on Hair/Beards**: EEVEE renders soft alpha hair cards with partial transparency; compositing onto bright green/red faction backdrops bleeds neon color through beards/hair. Clip hair/beard alpha hard (`Alpha > 0.35`) before rendering icons and use balanced 3-point `SUN` lighting instead of blown-out `AREA` lamps.

---

## 4. Blender 5.3, StudioMDL Parallelism & PowerShell Quirks

- **Blender 5.3 `io_scene_valvesource` handler noise**: Clear `bpy.app.handlers.depsgraph_update_post.clear()` at script start and export SMDs directly in pure Python.
- **Blender 5.3 Material nodes**: After `mat.use_nodes = True`, clear `nt.nodes.clear()` and create `ShaderNodeBsdfPrincipled` + `ShaderNodeOutputMaterial` explicitly (localized Blender builds rename default nodes!).
- **`studiomdl.exe` output staging & parallel batch safety**: `studiomdl.exe -game "<garrysmod>"` always writes to `<garrysmod>/models/<subdir>/`. For multi-character parallel porting (`/swarm`), give each character an exclusive `<pack>/<char_id>` subdir so concurrent `studiomdl.exe` runs never overwrite each other; move compiled files into `<addon>/models/<pack>/<char_id>/` and remove ONLY `<char_id>`'s staging dir (never delete the shared parent `<pack>` folder while sibling workers are compiling!).
- **No `.sw.vtx` in modern GMod**: `StudioMDL.exe` outputs `.mdl`, `.vvd`, `.dx80.vtx`, `.dx90.vtx` (and `.phy` for ragdolls).
- **PowerShell 5.1 gotchas**: No `&&` (use `; if ($LASTEXITCODE -eq 0) { ... }`). Pipe multi-line Python via here-string `@' ... '@ | & python -` or run a `.py` file.

---

## 5. MMD PMX & APlayBox (模之屋) Export Traps

- **Inside-out PMX normals**: `mmd_tools.core.pmx.save` + `load` expects `(loops[0], loops[k], loops[k+1])` (NOT reversed) with `(x, y, z) → (x, z, y)` and `uv = (u, 1 - v)`. Re-import and assert `outward_normals / total_tris > 0.70`.
- **Pink/magenta tint on white parts in PMX**: Set `is_shared_toon_texture = False; toon_texture = -1` for clean diffuse rendering across web viewers.
- **Standard Japanese MMD bone names**: Use exact standard Japanese names (`全ての親`, `センター`, `グルーブ`, `腰`, `下半身`, `上半身`, `上半身2`, `首`, `頭`, `左/右肩`, `左/右腕`, `左/右ひじ`, `左/右手首`, `親指０~２`, `人指/中指/薬指/小指１~３`, `左/右足`, `左/右ひざ`, `左/右足首`, `左/右つま先`, `左/右足ＩＫ`, `左/右つま先ＩＫ`) plus X-axis knee limits (`-179°..-0.5°`).
- **Blender `.blend1` junk**: Delete `.blend1` backups before zipping archives and run `mesh.validate(verbose=False)` before glTF/FBX export.
