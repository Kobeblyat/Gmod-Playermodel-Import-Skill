# Rigging, Decimation, Compilation & Export Pitfalls

Battle-tested failure modes caught during production runs and their exact fixes.

---

## 1. Mesh Topology & Decimation

- **Unwelded glTF / AI-sculpt seams**: Exported `.glb` meshes often split vertices along every UV/normal edge (hundreds of thousands of boundary edges). Always run `bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0001)` BEFORE decimating or weight smoothing — Blender stores UVs on Loops, so welding vertices preserves UVs cleanly.
- **Decimate `vertex_group` trap**: Using `invert_vertex_group=True` with `weight=1.0` freezes the protected region at 0% decimation and crushes the rest of the body into jagged PS1 polygons! Use **uniform Collapse Decimate** (`ratio ≈ 35000 / orig_tris`, `use_collapse_triangulate=True`) instead — it preserves face, torso, and all 5 fingers evenly.
- **Stale VertexGroup reference**: Calling `bpy.ops.object.modifier_apply` invalidates Python `VertexGroup` object references; use `obj.vertex_groups.clear()` instead of `obj.vertex_groups.remove(vg)`.

---

## 2. Weight Painting & Deformation Traps (Especially Chunky / Stylized Characters)

- **Why Blender Bone Heat fails on bulky characters**: Small air gaps between upper arms and ribs/belly or between inner thighs and fingers cause heat diffusion to bleed across gaps or fail outright on tiny non-manifold edges.
- **Proven solution — Anatomical Region Isolation + Topological Edge Laplacian Smoothing**:
  1. Strictly isolate regions before computing capsule weights:
     - **Arms vs Torso**: Separate strictly at the armpit plane; NEVER allow `L/R_UpperArm` weights on the torso flank/ribs, or raising arms overhead creates "flying squirrel" bat-wings and hip spikes!
     - **Overhanging Belly vs Thighs**: Keep front overhanging belly vertices free of `L/R_Thigh` weights so deep crouching does not pinch the waistband.
     - **Skull & Double Chin vs Neck**: Solidly lock the entire head + hanging chin onto `Head1`, blending into `Neck1` only along the collar ring below the jaw crease; otherwise a horizontal pinch cuts across the chin.
     - **Left vs Right Legs**: Below the crotch split Z, enforce strict `X >= 0` (`L`) vs `X < 0` (`R`) both in initial assignment and in Laplacian neighbor filtering.
     - **5 Fingers Isolation**: Assign each finger vertex exclusively to its OWN 3-bone finger chain (`Hand + FingerN/N1/N2`) and limit finger smoothing to **2 light passes** (vs 16–18 passes on body/limbs) so fingers curl into a tight fist without gluing together.
  2. Smooth weights ONLY along connected mesh edges (`adj[vi]`) so weights feather smoothly across shoulder/armpit/crotch skin while NEVER jumping across air gaps.
  3. Always cap to **max 3 bones/vertex** and normalize to `1.0`.
- **Verify with true world-axis poses**: ValveBiped local axes are rotated relative to world space (e.g., `UpperArm` local `Z` swings front/back while world `Y` raises arms overhead). Convert world-axis test angles via `R.inverted() @ world_axis` so your stress-test poses actually test arms overhead, forward rifle aim, deep crouch, running stride, and fist curl!

---

## 3. Blender 5.3 / Addon / PowerShell Quirks

- **Blender 5.3 `io_scene_valvesource` handler noise**: Unregistered Blender Source Tools handlers can spam `AttributeError: 'Scene' object has no attribute 'vs'`. Clear `bpy.app.handlers.depsgraph_update_post.clear()` at the start of scripts and write SMD files directly in pure Python (faster, cleaner, exact control over weights and proportion SMDs).
- **Blender 5.3 Material nodes**: After `mat.use_nodes = True`, do not assume `nt.nodes.get("Principled BSDF")` exists on newly created materials across locales; clear `nt.nodes.clear()` and create `ShaderNodeBsdfPrincipled` + `ShaderNodeOutputMaterial` explicitly.
- **`studiomdl.exe` output directory**: `studiomdl.exe -game "<garrysmod>"` always writes outputs into `<garrysmod>/models/<subdir>/`. Ensure that staging directory exists before compiling, then move compiled files into `<garrysmod>/addons/<id>/models/<subdir>/` and remove the empty root staging folder.
- **No `.sw.vtx` in modern GMod**: GMod's `StudioMDL.exe` outputs `.mdl`, `.vvd`, `.dx80.vtx`, `.dx90.vtx` (and `.phy` for ragdolls) — do not expect `.sw.vtx`.
- **PowerShell gotchas**:
  - PowerShell 5.1 does not support `&&`; use `; if ($LASTEXITCODE -eq 0) { ... }`.
  - Never pass double-quoted Python strings inside single-quoted `-c '...'` to native `python.exe`; pipe a here-string `@' ... '@ | & python -` or run a `.py` file.

---

## 4. MMD PMX & APlayBox (模之屋) Export Traps

- **Inside-out PMX normals**: `mmd_tools.core.pmx.save` + `load` expects `(loops[0], loops[k], loops[k+1])` (NOT reversed!) with `(x, y, z) → (x, z, y)` and `uv = (u, 1 - v)`. Always re-import the exported `.pmx` with `mmd_tools.import_model` and assert `outward_normals / total_tris > 0.70`!
- **Pink/magenta tint on white parts in PMX**: Setting `is_shared_toon_texture = True; toon_texture = 0` causes viewers without MMD's `Data/toon01.bmp` to tint bright areas magenta. Set `is_shared_toon_texture = False; toon_texture = -1` for clean PBR-style diffuse rendering everywhere.
- **Standard Japanese MMD bone names**: APlayBox's online 3D pose dropdown (`姿势`) and MMD `.vmd` dances require exact Japanese names (`全ての親`, `センター`, `グルーブ`, `腰`, `下半身`, `上半身`, `上半身2`, `首`, `頭`, `左/右肩`, `左/右腕`, `左/右ひじ`, `左/右手首`, `親指０~２`, `人指/中指/薬指/小指１~３`, `左/右足`, `左/右ひざ`, `左/右足首`, `左/右つま先`, `左/右足ＩＫ`, `左/右つま先ＩＫ`) plus X-axis knee limits (`-179°..-0.5°`) on Foot IK links.
- **Blender `.blend1` junk**: Delete `.blend1` backups before zipping archives and run `mesh.validate(verbose=False)` before glTF/FBX export.
