# gmod-playermodel-npc-pipeline
> 一站式 AI Agent Skill：将任意未绑骨或已绑骨的 3D 人形角色模型（GLB / FBX / OBJ / Blend）全自动转换为可直接游玩的 **Garry's Mod 玩家模型 + 第一人称手臂（C-Arms）+ 友方 NPC + 敌方 NPC + 自动渲染 Spawnmenu UI 图标**，并支持一键导出 **模之屋（APlayBox）标准 MMD PMX / FBX / GLB / Blend** 绑骨包。
An end-to-end Agent Skill for converting 3D character models into production-ready **Garry's Mod** Playermodel & Friendly/Hostile NPC addons (with automated 512×512 Spawnmenu UI icons, 56-bone `ValveBiped` rigging, zero-rotation-delta Proportion Trick, 15-solid ragdoll physics, and optional MMD PMX / APlayBox packaging).
---
## 核心特性 / Features
- **全套 GMod 插件一键生成**：
  - **玩家模型（Playermodel）**：挂载 `m_anm.mdl`，默认身高校准至 `70 HU`（眼高 `64–65 HU`，原生契合 GMod 第一人称视角）。
  - **第一人称手臂（C-Arms）**：自动切分手臂与手套并贴合 `c_arms_citizen.mdl` 骨骼，挂载 `weapons/c_arms_animations.mdl`，兼容所有标准武器与 SWEP。
  - **友方 NPC**：挂载 `humans/male_shared.mdl` 等完整市民动作，注册为 `npc_citizen`（`citizentype = 4` 防模型被覆盖）。
  - **敌方 NPC**：挂载 `combine_soldier_anims.mdl`，注册为 `npc_combine_s`（主动攻击、战术掩护与投雷，自带 `lefthand` 附着点）。
- **自动渲染 512×512 NPC 生成菜单 UI 图标**：
  - 无需手动进游戏截图！内置 `render_npc_icons.py` 通过 Blender EEVEE 自动渲染绿色友方 / 红色敌对阵营渐变背景与轮廓光图标，直接输出至 `materials/entities/` 并写入 Lua `IconOverride`。
- **靠谱的骨骼绑定与权重方案**：
  - 直接从本地 GMod VPK 提取官方 56 根 `ValveBiped.Bip01_*` 参考骨架（含双手 30 根手指骨）。
  - **零旋转差 Proportion Trick（`predelta autoplay`）**：保留胖/矮/二次元等非标准体型比例，彻底避免动画拉瘦、拧麻花或关节反折。
  - **解剖分区隔离 + 网格拓扑拉普拉斯平滑权重**：避免腋下肋骨粘连、大腿内侧串权重、五指粘连与下巴/腰带挤压，严格裁剪为 Source 引擎单顶点最多 3 骨骼且归一为 `1.0`。
- **完整物理布娃娃与贴身命中判定**：
  - 基于角色实际体型生成 **15 个独立单凸包物理碰撞体（`.phy`）+ 14 组人体关节限位**，以及 **17 个局部空间 Hitbox**。
- **PBR 自动转 Source 材质**：
  - 自动反转 glTF OpenGL 法线绿通道为 DirectX 法线，将 Roughness/Metallic 转换为法线 Alpha 高光遮罩与 `$phongexponenttexture`，调用 GMod 官方 `vtex.exe` 编译 2K VTF。
- **二进制级自动化验收**：
  - `verify_gmod_addon.py` 自动校验 MDL v48 骨骼/序列/比例标志位/IK 链/附着点矩阵/PHY 凸包数量、VMT/VTF 贴图头、Lua 引用以及 512×512 PNG 图标。
- **可选模之屋（APlayBox）/ MMD 多格式导出**：
  - `export_aplaybox_pmx.py` 支持一键导出真实米制（~1.77m）`.blend` / `.fbx` / `.glb`、**59 根标准日文骨骼 MMD `.pmx`（含足部/脚尖 IK 与膝盖限位）**、以及可直接上传模之屋的免密 `.zip` 压缩包。
---
## 环境依赖 / Prerequisites
- **操作系统**：Windows（用于运行 GMod 原生 SDK 工具）
- **Garry's Mod**：需包含 `bin/studiomdl.exe`、`bin/vtex.exe` 以及 `garrysmod/garrysmod_dir.vpk`
- **Blender**：4.x / 5.x（使用其内置 Python 与 EEVEE 渲染器，无需额外安装第三方 Python 包）
- **可选插件**：若需导出 MMD `.pmx`，在 Blender 中安装启用 `mmd_tools` 扩展即可
---
## 目录结构 / Repository Structure
```text
gmod-playermodel-npc-pipeline/
├── SKILL.md                         # 主工作流与 6 阶段执行规范
├── README.md                        # 项目说明文档
├── references/
│   ├── valve-source-specs.md        # Source 引擎硬性规范（坐标系、VTF/VMT、Proportion Trick、附件与 PHY）
│   └── rigging-pitfalls.md          # 实战踩坑记录（裂边焊接、Decimate 陷阱、防串权重、PMX 法线与 toon）
└── scripts/
    ├── vpk_mdl_utils.py             # 零依赖纯 Python VPK 提取与 MDL v48 / VVD / PHY 解析库
    ├── render_npc_icons.py          # 自动渲染 512×512 友方/敌方 NPC Spawnmenu UI 图标
    ├── verify_gmod_addon.py         # GMod 插件全量二进制、贴图、Lua 与 UI 图标验收工具
    └── export_aplaybox_pmx.py       # 绑骨模型多格式导出工具（MMD PMX / FBX / GLB / Blend / 模之屋 ZIP）
```
---
