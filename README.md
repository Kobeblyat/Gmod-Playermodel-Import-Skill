# gmod-playermodel-npc-pipeline (v2.1)

> 一站式 AI Agent Skill：将任意**未绑骨静态模型（GLB / OBJ / Blend）**或**已绑骨游戏角色（UE4 / FBX / Blend，单角色或文件夹批量多角色）**全自动转换为可直接游玩的 **Garry's Mod 玩家模型（男/女双骨架支持）+ 第一人称手臂（C-Arms）+ 友方 NPC + 敌方 NPC + 自动渲染 Spawnmenu UI 图标**。内置**零幻觉 Source 构建库（`source_build_kit.py`，弱模型也不会写崩 SMD/PHY/QC/Lua）**、VTF 透明通道健康度体检与 Lua Realm 守卫校验，并支持一键导出 **模之屋（APlayBox）标准 MMD PMX / FBX / GLB / Blend** 绑骨包。

An end-to-end Agent Skill for converting both **unrigged 3D sculpts** and **pre-rigged multi-material UE4/game characters** (single models or multi-character packs in parallel) into production-ready **Garry's Mod** Playermodels & Friendly/Hostile NPCs — featuring a **zero-hallucination Source build kit (`source_build_kit.py`)**, automated 512×512 Spawnmenu UI icons, 56-bone `ValveBiped` male/female zero-rotation-delta Proportion Trick, 15-solid convex ragdoll physics, VTF alpha health & Lua realm auditing, and optional MMD PMX / APlayBox packaging.

---

## 核心特性 / Features

- **全套 GMod 插件一键生成（男女双骨架零畸变）**：
  - **玩家模型（Playermodel）**：男性挂载 `m_anm.mdl`，女性挂载 `f_anm.mdl`，身高校准至 `70 HU`（眼高 `64–65 HU`，脚底严格贴地 `Z = 0.000`）。
  - **第一人称手臂（C-Arms）**：自动切分手臂/袖口/手套并精准拟合 `c_arms_citizen.mdl` 骨骼，挂载 `weapons/c_arms_animations.mdl`，兼容所有标准武器与 SWEP。
  - **友方 NPC**：男性挂载 `humans/male_shared/ss/gestures/postures.mdl`，女性挂载 `humans/female_*`，注册为 `npc_citizen`（`citizentype = 4` 防模型被覆盖）。
  - **敌方 NPC**：挂载 `combine_soldier_anims.mdl`（女性角色自动基于同一套权重额外烘焙一份 `m_anm` 零旋转差网格，确保联合军动作零畸变），注册为 `npc_combine_s`（自带 `lefthand` 投雷附着点）。
- **双路径极速绑骨与零幻觉构建库**：
  - **Path A（无骨骼静态模型，内置 `scripts/source_build_kit.py`）**：自动焊接裂边、均匀减面、**连通分量 1 秒自动识别五指（`find_5_finger_tips_from_hand_mesh`，彻底杜绝手切手指死循环）**、解剖分区隔离权重 + 拓扑边拉普拉斯平滑，直接调用库函数导出严格规范的 SMD / 15 凸包布娃娃 PHY / 17 Hitboxes / C-Arms / 4 套 QC / 双端 SHARED Lua，彻底防止大模型手写格式导致 StudioMDL 崩溃或布娃娃缺失。
  - **Path B（已绑骨 UE4 / 游戏拆包模型，内置 `scripts/ue4_retarget_pipeline.py`）**：直接读取原厂骨骼与工作室级蒙皮权重并映射到 ValveBiped（含扭转骨合并、`FACIAL_*` 归入 `Head1`、跨多骨架父链自动回溯斗篷/头发/挂件骨骼），自动剔除双人副本/叠模帽衫/悬浮道具，单角色数分钟即可跑通，配合多智能体 `/swarm` 可并发批量移植整个角色合集！
- **多材质 PBR 自动转 Source 材质**：
  - 自动区分 **glTF OpenGL 法线（需反绿通道）** 与 **UE4 DirectX BC5 `_N`/`_NR` 法线（不重复反转并自动重建 Z 通道）**。
  - 完整解析 Blender 节点树（`HUE_SAT` 亮度、`ColorRamp`、温和 AO、忽略未连线 `MIX_RGB Color2`、皮肤金属度归零），智能区分毛发/胡须 `$alphatest`（自动修正 `_HSR.Color` 误连，优先真实 `_HSR.Alpha` 防游戏内头发变薄纱）与墨镜半透镜片 `$translucent`（不误伤不透明镜框）。
- **自动渲染 512×512 NPC 生成菜单 UI 图标**：
  - 内置 `render_npc_icons.py` 采用均衡三点 `SUN` 布光（白发/白皮不过曝）与毛发硬裁剪（无绿/红阵营背景溢色），PID 隔离临时文件支持多任务并发，直接输出至 `materials/entities/`。
- **完整物理布娃娃、贴身受击盒与全量自动化验收**：
  - 生成 **15 个严格单凸包物理碰撞体（`.phy`）+ 14 组关节限位 + 13 组碰撞对** 以及 **17 个局部空间 Hitbox**。
  - `verify_gmod_addon.py` 自动校验所有 MDL v48 骨骼/序列/比例标志位/IK 链/附着点矩阵/PHY 凸包数量、VMT/VTF 贴图头、**`$alphatest` 毛发贴图 Alpha 分位数体检（防游戏内头发半透薄纱）**、**Lua Realm 守卫校验（严禁 `if SERVER then return end` 导致 NPC 刷不出来）**以及 512×512 PNG 图标。
- **可选模之屋（APlayBox）/ MMD 多格式导出**：
  - `export_aplaybox_pmx.py` 支持一键导出真实米制（~1.77m）`.blend` / `.fbx` / `.glb`、**59 根标准日文骨骼 MMD `.pmx`** 及免密 `.zip` 上传包。

---

## 环境依赖 / Prerequisites

- **操作系统**：Windows（用于运行 GMod 原生 SDK 工具）
- **Garry's Mod**：需包含 `bin/studiomdl.exe`、`bin/vtex.exe` 以及 `garrysmod/garrysmod_dir.vpk`
- **Blender**：4.x / 5.x（使用其内置 Python 与 EEVEE 渲染器，无需额外安装第三方 Python 包）
- **可选插件**：若需导出 MMD `.pmx`，在 Blender 中启用 `mmd_tools` 扩展即可

---

## Quick Start / 使用示例

将本仓库放到 AI Agent 的 skills 目录后，直接发送指令即可：

- **单角色移植（无骨骼或已绑骨均可）**：
  > 根据 `gmod-playermodel-npc-pipeline` 技能，把当前文件夹里的 `character.glb` 移植成 GMod 玩家模型、第一人称手臂以及友方/敌方 NPC，绑骨和菜单图标全都交给你。
- **文件夹多角色批量并行移植（搭配 `/swarm`）**：
  > `/swarm` 把 `<GMOD_DIR>\addons\my_pack` 里面的全部角色模型都移植进 GMod，包含玩家模型、C-Arms、友方/敌方 NPC 和菜单图标。
- **直接调用 UE4 批量直转脚本**：
  ```powershell
  & "blender.exe" --background --python "scripts/ue4_retarget_pipeline.py" -- `
    --blend "path/to/character.blend" `
    --char-id ajax `
    --pack-id my_pack `
    --gender male `
    --addon-dir "<GMOD_DIR>\addons\my_pack" `
    --game-dir "<GMOD_DIR>" `
    --work-dir "work/ajax"
  ```

---

## 目录结构 / Repository Structure

```text
gmod-playermodel-npc-pipeline/
├── SKILL.md                         # 主工作流、零幻觉铁律与 6 阶段执行规范（Path A 无骨骼 & Path B 已绑骨）
├── README.md                        # 项目说明文档与 Quick Start
├── references/
│   ├── valve-source-specs.md        # Source 引擎硬性规范（SMD 精确格式、14 关节限位 QC、SHARED Lua 模板、VMT、UE4 映射）
│   └── rigging-pitfalls.md          # 实战踩坑记录（DirectX BC5 法线、HSR.Alpha 薄纱雷、UV 接缝采样、并行隔离等）
└── scripts/
    ├── vpk_mdl_utils.py             # 零依赖纯 Python VPK 提取与 MDL v48 / VVD / PHY 解析库
    ├── source_build_kit.py          # 零幻觉 Source 构建库（五指识别/零旋转差烘焙/SMD/15凸包PHY/Hitbox/C-Arms/QC/Lua）
    ├── ue4_retarget_pipeline.py     # UE4 / 游戏原厂骨架 -> ValveBiped 全自动直转与编译管线
    ├── render_npc_icons.py          # 自动渲染 512×512 友方/敌方 NPC Spawnmenu UI 图标（SUN 布光 + 防溢色）
    ├── verify_gmod_addon.py         # GMod 插件全量二进制、VTF Alpha 健康度、Lua Realm 守卫与 UI 图标验收工具
    └── export_aplaybox_pmx.py       # 绑骨模型多格式导出工具（MMD PMX / FBX / GLB / Blend / 模之屋 ZIP）
```
