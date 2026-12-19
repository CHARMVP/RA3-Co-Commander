# RA3 Co-Commander v1 系统设计文档（原版 1.12）

- **目标游戏基线**：Command & Conquer: Red Alert 3 原版 **v1.12**（`ra3_1.12.game`，32 位 x86，FileVersion `1.12.3444.25830`）
- **支持模式**：单机遭遇战（Skirmish）；**不支持也不允许用于联机对战**
- **配套验证报告**：[技术可行性验证报告](./feasibility.md)

---

## 1. 设计目标与 v1 范围边界

### 1.1 核心定位

RA3 Co-Commander 是一个**分层人机协同副指挥官（AI Co-Commander）**，采用**三方协同控制架构**：

1. **人类玩家（最高优先级）**：下达高层战略意图，随时可手动接管任意单位或建筑，不被抢鼠标、不被抢选框。
2. **游戏原生遭遇战 AI（默认底座）**：承接基础运营、常规生产、采矿、常规防守与空闲部队的默认调度，避免外部 Agent 从零重造整套 RTS 宏观引擎。
3. **Co-Commander Agent（战略编排 + 局部战术/微操接管）**：
   - **大模型（LLM）**负责理解玩家战略指令、按需加载知识与 Skill、分配控制权（调整托管范围、租借小队）、选择战术与微操参数，并在战后复盘沉淀候选经验；
   - **确定性本地控制器**负责将大模型选定的战术/微操以 **5～15 Hz** 频率执行，绝不让大模型逐帧微操。

### 1.2 v1 范围边界

| 维度 | v1 纳入范围 | v1 刻意不做 |
|---|---|---|
| 游戏版本 | 原版 1.12（主测 Retail `0x4A53BB67`；架构预留 Steam `0x50185C01` 双配置） | 1.13、日冕/Remix 等大型 Mod（后续通过 `knowledge/<profile>/` 扩展） |
| 对局模式 | 单机遭遇战（1v1 / 2v2 离线固定测试地图起步） | 联机对战、战役剧情脚本 |
| 阵营起步 | 优先验证单阵营完整闭环（如苏军），再扩展盟军与帝国 | 开局一次性铺齐三阵营全套战术 |
| 控制接口 | 进程内 x86 C++ 桥接 DLL + 本地 Named Pipe IPC | 截屏 OCR + 模拟键鼠（仅保留 `config/controls/` 兼容扩展位） |
| 交互方式 | 文本控制台 / 轻量桌面面板 + 全局急停热键 | 语音 ASR/TTS（作为 M4+ 可选输入源） |
| 智能体形态 | 单战略编排器 + 按需 Skill 路由 + 多小队确定性微操器 | 多 Agent 自由对话协商、端到端强化学习、全图透视作弊 |

---

## 2. 核心机制：三方控制权与多小队租约模型

### 2.1 三方所有权层级

游戏中每个己方单位与生产建筑在任意时刻只归属一个**控制权所有者**，优先级严格单调递减：

```text
PLAYER（玩家手控） > AGENT_LEASE（Agent 战术/微操租约） > NATIVE_AI（原生 AI 默认托管）
```

| 角色 | 单位控制权 | 生产建筑控制权 | 互相约束 |
|---|---|---|---|
| `PLAYER` | 玩家完全手控 | 玩家独占生产队列、建造与取消 | Native AI 与 Agent 均**禁止**对其发令 |
| `NATIVE_AI` | 原生 AI 自主编组与交战 | 原生 AI 自主排产、建造与放置 | 使用私有选中集，不干扰玩家 UI 选框；可被 Agent 按规则租借出战斗单位 |
| `AGENT_LEASE` | 由 Agent 的某个 `SquadLease` 独占执行战术/微操 | v1 默认不直接替代建筑放置，仅对原生 AI 生产施加密钥/门控或回收建筑给玩家 | 租约期内屏蔽原生 AI 对该组单位的任何编组/移动/攻击指令 |

### 2.2 控制权切换与生产归属继承

- **两种开局默认模式**（参考半自动副官思路）：
  - **指定托管（Selected Mode）**：开局所有单位和建筑归 `PLAYER`，仅玩家显式授权的单位/建筑归 `NATIVE_AI` 或 `AGENT`。
  - **全局托管（Full Mode，推荐副指挥官默认模式）**：开局基地运营与常规兵力归 `NATIVE_AI`，玩家随时按热键收回核心手控编队或某条产线，Agent 按战略指令从 `NATIVE_AI` 池中租借小队执行专项任务。
- **生产归属继承**：
  - 在引擎单位生产完成通知点挂钩：归属 `NATIVE_AI` 的生产建筑产出的新单位自动进入 `NATIVE_AI` 池；被玩家收回为 `PLAYER` 的建筑产出的单位自动进入 `PLAYER` 池。
  - 判定发生在**生产完成瞬间**，不追溯已产出单位。
- **玩家抢占优先**：
  - 一旦玩家显式收回单位（或手动对其下令且开启“手动即抢占”策略），对应单位立即从 `AGENT_LEASE` 中剔除，释放给 `PLAYER`，Agent 收到 `unit_reclaimed` 事件并重新评估剩余编队。

### 2.3 多小队租约（Multi-Squad Lease）

相比“全局只允许一个任务”的单任务模式，v1 在桥接层与运行时均支持**多小队并发租约**（例如 A 队执行北矿防守，B 队执行铁锤坦克绕后骚扰，后方基地与 C 队继续由原生 AI 自主运营）：

```text
           acquire_lease(filter/unit_ids, ttl_frames, skill_id)
NATIVE_AI ─────────────────────────────────────────────────────▶ AGENT_LEASE
    ▲                                                                 │
    │   complete / fail / timeout(ttl) / estop / release_lease        │
    └─────────────────────────────────────────────────────────────────┘
                                                                      │
                                         player reclaim / manual take │
                                                                      ▼
                                                                   PLAYER
```

每个 `SquadLease` 包含：
- `lease_id`：全局唯一租约 ID；
- `unit_ids`：锁定的己方活体单位 ID 列表（只接纳可战斗移动单位，默认排除采矿车、MCV、未展开建筑核心、建筑）；
- `ttl_frames`：最大逻辑帧有效期（如突袭 900 帧、集火 450 帧、驻守可续约），到期或 IPC 断连后 **C++ 桥接层自动释放租约并归还 `NATIVE_AI`**，避免外部进程崩溃导致部队“变僵尸”；
- `task_id` / `micro_skill`：绑定的战术任务与微操控制器。

---

## 3. 四层系统架构

```text
                玩家文字 / 热键指令（及全局急停热键）
                                │
                                ▼
┌─────────────────────────────────────────────────────────────┐
│ L4 · 战略与 Skill 编排层（Python + LLM，事件驱动 / 低频）      │
│  · 意图解析 → 结构化战略计划 & 托管策略调整                    │
│  · 元数据按需路由加载 skills/{macro,tactics,micro}/           │
│  · 权威命令账本（proposed→validated→accepted→effect→feedback）│
│  · 战后复盘器 → 生成 skills/_candidates/ 候选经验             │
└───────────────────────────────┬─────────────────────────────┘
                                │ 结构化任务 + 小队租约 + Skill 参数
                                ▼
┌─────────────────────────────────────────────────────────────┐
│ L3 · 战术与微操运行时（Python asyncio + Pydantic，5~15 Hz）   │
│  · Multi-Squad Lease Manager（多小队租约生命周期与冲突仲裁）   │
│  · Tactical State Machines（集结、守点、包抄、撤退重组）       │
│  · Deterministic Micro Controllers（残血拉扯、集火、F 技能）   │
│  · 事实查询服务（读取 knowledge/vanilla_1.12/ 兵种与克制表）   │
└───────────────────────────────┬─────────────────────────────┘
                                │ L2 · 本地 Named Pipe IPC
                                │ (\\.\pipe\RA3CoCommander, 长度前缀 JSON)
                                ▼
┌─────────────────────────────────────────────────────────────┐
│ L1 · 进程内原生桥接 DLL（C++ x86，注入 ra3_1.12.game）        │
│  · Build Profile + AOB 字节级 Fail-Closed 启动自检            │
│  · 原生 AI 宿主挂载 + 私有选组隔离 + 生产归属继承 Hook         │
│  · 三方消息拦截器（过滤 AI 对 PLAYER / AGENT_LEASE 单位发令）  │
│  · 主线程命令派发队列（GameMessage 优先，AIUpdate 辅助校验）   │
│  · 合法迷雾内战况快照采集器（GameLogic 对象表 + 迷雾判定）     │
└───────────────────────────────┬─────────────────────────────┘
                                │ 原生引擎内存与函数调用（仅单机）
                                ▼
                Red Alert 3 v1.12 (ra3_1.12.game, x86)
```

### 3.1 L1：进程内原生桥接 DLL（C++ x86）

设计原则：**极简、线程安全、Fail-Closed、业务无关**。DLL 不懂大模型也不懂阵营策略，只提供可靠的控制权隔离、合法观测和原语执行。

1. **构建识别与 Fail-Closed 校验**：
   - 不依赖目录名或单一文件 SHA-256（允许常见的 4GB LAA 补丁）；
   - 按 PE `TimeDateStamp` 匹配构建表（Retail `0x4A53BB67` / Steam `0x50185C01`），并对所有 Hook 点、关键函数头、虚表指针执行字节级特征校验；**任意一项不符即拒绝安装 Hook 并上报诊断码**。
2. **原生 AI 托管与三方权限过滤**：
   - 对局初始化时为本地玩家挂载原生遭遇战 AI（参考 `Player::createAI` 机制）；
   - 拦截本地 AI 的选组消息与单位/生产消息，维护 AI 私有选组；
   - 派发给单位的 AI 指令按集合 `allowed = owned_by_local && !in_player_manual && !in_active_agent_lease` 过滤；
   - 派发给生产建筑的 AI 指令（`0x205` / `0x207` / `0x209`）按建筑权限表与宏观调度门（推进/暂缓）过滤。
3. **主线程安全的命令派发器**：
   - 外部 IPC 线程收到命令后写入无锁/互斥命令队列，在游戏逻辑帧主线程消费；
   - **优先通过原生 `GameMessage` 队列派发**（移动 `0x214`、攻击移动 `0x215`、攻击 `0x20d`、区域警戒 `0x218`、停止 `0x21a`，以及待实机确认的姿态/副技能消息号），确保动画、寻路、队列与原生 AI 过滤语义完全一致；
   - 保留单位 `AIUpdate`（`Thing+0x374`）直调作为调试与降级参考路径。
4. **合法迷雾内战况快照采集**：
   - 优先遍历引擎 `GameLogic` 活体对象表（目标耗时 `< 1 ms/帧`），**禁止采用全进程提交内存暴力扫描**（避免数百毫秒卡顿与误读战争迷雾）；
   - 己方单位采集：`id`、`template_hash`、`owner_idx`、`pos(x,y,z)`、`hp`、`hp_max`、`control_owner(PLAYER|NATIVE_AI|AGENT_LEASE)`、`lease_id`；
   - 敌方单位必须经过游戏原生可见性/战争迷雾判定后才允许输出；离开视野的敌军只由上层 L3 保留带 `last_seen_frame` 的过期记忆，桥接层绝不暴露迷雾内实时位置。
   - 经济与对局元数据：`frame`、`match_state`、`credits`、`power_produced`、`power_consumed`（读取不到时标为 `null` / `unknown`，绝不填 `0`）。

### 3.2 L2：本地 IPC 协议（Named Pipe）

选择 **Windows Named Pipe**（`\\.\pipe\RA3CoCommander.<pid>`），采用**4 字节小端长度前缀 + UTF-8 JSON 帧**（高可读、易调试、延迟 `< 1 ms`，无需在 32 位 DLL 内嵌重型 HTTP 服务器）。

核心消息类型：

| 方向 | `type` | 说明 |
|---|---|---|
| Python → DLL | `hello` | 协商 `protocol_version`、校验 `pid` / `build_tag` |
| DLL → Python | `hello_ack` | 返回引擎校验状态、构建标签、当前对局状态 |
| DLL → Python | `state_snapshot` | 按 `5~10 Hz` 推送合法战场快照（带单调递增 `frame` 与 `seq`） |
| DLL → Python | `game_event` | 低延迟推送离散事件：`unit_born`、`unit_lost`、`lease_expired`、`unit_reclaimed`、`base_attacked` |
| Python → DLL | `lease_acquire` | 请求从 `NATIVE_AI` 租借指定单位 ID（或按条件匹配）并设置 `ttl_frames` |
| Python → DLL | `lease_renew` / `lease_release` | 续约或提前归还控制权给 `NATIVE_AI` |
| Python → DLL | `squad_order` | 对指定 `lease_id`（或其子集 `unit_ids`）下发语义原生指令（`move` / `attack_move` / `attack` / `guard` / `stop` / `ability`） |
| Python → DLL | `build_order` | Agent 底层基建操作原语：直接构造 `0x207`/`0x208`/`0x209`/`0x20A`/`0x205` 原生消息（含在空闲矿位 `OreNode` 自动排队与吸附放置矿场 `build_refinery_at_ore`） |
| Python → DLL | `delegation_update` | 调整原生 AI 暂停/恢复、宏观生产门控或建筑托管状态 |
| Python → DLL | `estop` | 紧急停止：立即清空待派发队列、释放全部 `AGENT_LEASE`、可选暂停原生 AI |
| DLL → Python | `cmd_ack` | 权威回执：`accepted` / `rejected(reason)` / `applied_unit_count` |

### 3.3 L3：战术与微操运行时（Python `asyncio` + Pydantic）

- **WorldState Store**：维护最新合法快照、敌军 `last_seen` 缓存（带过期衰减）、单位血量变化率与受袭检测。
- **Lease Manager**：维护全部活跃 `SquadLease`，防止两个战术任务抢同一单位；定时续约；监控心跳与游戏失焦。
- **Tactical Runner（状态机 / 行为树）**：实现可组合的战术原语：
  - `defend_area`（驻守矿区/要道，超出警戒半径不追击）
  - `rally_and_assault`（先在真实队员位置集结，达 2/3 或超时后攻击移动）
  - `flank_harass`（绕路打击矿车/后排，遇强拦截即撤离）
  - `scout_recon`（派 1～2 个侦察单位按航点巡查探图，可开启固守模式，遇强威胁按斥力向量避开敌方火力）
  - `retreat_regroup`（有序撤回集合点并交还原生 AI 维修/补员）
- **Deterministic Micro Controllers（5～15 Hz 评估，节流发令）**：
  - 评估频率（如 10 Hz）≠ 发令频率：同一单位对相同目标/相近坐标的重复指令做去重与最小间隔冷却（如 `>= 300 ms`），避免打断单位攻击前摇；
  - 首批确定性微操器：
    1. `pull_low_hp`：残血低于 `retreat_hp_ratio` 立即向安全向量后撤，高于恢复线或脱离火力后归队；
    2. `focus_fire`：结合 `knowledge/vanilla_1.12/counters.yaml` 的克制权重 + 残血斩杀系数选择最优可见目标；
    3. `secondary_ability_trigger`（M3 扩展）：针对具体兵种（如铁锤汲取光束、双刃空投/撤离、海啸开盾等）的冷却/血线触发器。

### 3.4 L4：战略与 Skill 编排层（LLM）

- **触发时机（事件驱动，而非定时轮询）**：
  1. 玩家发出新的自然语言指令（如“二队守北矿，残血就拉走，顺便把后方车厂交给 AI 爆防空”）；
  2. 高优先级战场事件（主矿/分矿受袭、活跃战术任务失败/完成、侦测到敌方关键转型单位）；
  3. 距上次战略复审超过设定周期（如 30～45 秒）且局势发生显著变化。
- **Skill 按需路由**：
  - 启动时仅扫描 `skills/**/*.md` 的 **YAML Frontmatter** 建立轻量索引；
  - 每次决策前按 `{faction, enemy_faction, phase, player_intent, spotted_tags}` 召回 Top-K（通常 **1～3 个**）相关 Skill 正文注入上下文，严格控制单次 Prompt 预算（如 `<= 12 KiB`）。
- **结构化决策输出（Tool Calling / JSON Schema）**：
  - LLM 只能调用受限白名单工具：`set_macro_policy`、`create_tactical_task`、`update_task_params`、`cancel_task`、`query_unit_counter`、`report_to_player`；
  - **指令本身不自带执行权**：所有输出先经 Pydantic Schema 与业务守卫校验（目标区域合法、编队存在、不碰 `PLAYER` 单位、未过期）。
- **五阶段权威命令账本（Command Ledger）**：
  每条战略/战术决策持久化记录完整因果链（JSONL / SQLite）：
  ```text
  proposed（模型提出） → validated（规则校验） → accepted（DLL 确认入队）
  → observed_effect（N 秒内观测到位移/交火/撤退/战损） → feedback（摘要回传下一轮决策）
  ```
- **战后复盘与 Skill 进化**：
  - 对局结束后，离线复盘器读取命令账本与关键时间线，生成复盘报告及**候选 Skill 补丁**写入 `skills/_candidates/`；
  - 必须经人工审核或回放/测试局验收后，才合入正式 `skills/`，严禁对局中或未经审核自动覆写正式知识库。

---

## 4. 知识库与 Skill 仓库组织规范

```text
RA3-Co-Commander/
├── doc/                            # 设计与可行性文档
│   ├── design.md
│   └── feasibility.md
├── knowledge/                      # 客观事实库（单一事实源，代码与 LLM 共用）
│   └── vanilla_1.12/               # 按版本/Mod 隔离，未来可扩展 corona_3.259/
│       ├── units.yaml              # 单位模板名、SAGE 哈希、造价、科技、定位、副技能
│       ├── counters.yaml           # 兵种克制矩阵与集火基础优先级
│       └── maps/                   # 测试地图语义区域定义（矿区、集合点、咽喉）
├── skills/                         # 按需加载的声明式技能库（Markdown + YAML Frontmatter）
│   ├── macro/                      # 常见运营策略与托管节奏
│   ├── tactics/                    # 战术克制与多线协同剧本
│   ├── micro/                      # 微操技能说明与参数规范（对应 src/micro/）
│   └── _candidates/                # 战后 LLM 自动总结的候选 Skill（审核后转正）
├── config/
│   └── controls/
│       ├── native_orders_1.12.yaml # 语义动作 -> 1.12 原生 GameMessage 编号
│       └── hotkeys_default.yaml    # 语义动作 -> 默认键鼠热键（兼容/教学提示）
├── native/                         # C++ x86 进程内桥接 DLL 与启动器（MSVC x86）
│   ├── src/
│   └── tests/                      # 离线 PE/AOB 签名与状态机单测
├── src/                            # Python 运行时（asyncio + Pydantic）
│   ├── ipc/                        # Named Pipe 客户端与协议模型
│   ├── state/                      # WorldState、迷雾记忆与事件提取
│   ├── runtime/                    # Lease Manager 与战术状态机
│   ├── micro/                      # 确定性微操执行器（与 skills/micro/ 对应）
│   ├── agent/                      # LLM 编排、Skill 路由器、命令账本、复盘器
│   └── ui/                         # 控制台 / 轻量状态与急停面板
└── memory/                         # 运行期日志与历史战局账本（不纳入静态知识库）
```

### 4.1 关键 Schema 约定

- **兵种克制（`knowledge/vanilla_1.12/counters.yaml`）**：
  ```yaml
  allied_vindicator:
    template: AlliedAntiGroundAircraft
    roles: [air, anti_armor, anti_infantry]
    strong_against: [soviet_hammer_tank, soviet_flak_trooper]
    weak_against: [soviet_bullfrog, soviet_mig, empire_mecha_tengu]
    base_target_priority: 85
  ```
- **Skill 元数据头（`skills/{macro,tactics,micro}/*.md`）**：
  ```yaml
  ---
  id: micro-pull-low-hp
  layer: micro                       # macro | tactics | micro
  profile: vanilla_1.12
  faction: any                       # soviet | allied | empire | any
  applies_to: [armor, infantry]
  executor: src/micro/pull_low_hp.py # 仅 micro/tactics 层绑定本地执行器
  tags: [survival, retreat, armor]
  params:
    retreat_hp_ratio: { type: float, default: 0.30, min: 0.10, max: 0.60 }
    reengage_hp_ratio: { type: float, default: 0.55 }
  ---
  ```
- **玩家自然语言指令落地的标准任务协议（`TacticalTask`）**：
  ```json
  {
    "task_id": "t_001",
    "task_type": "defend_area",
    "squad_selector": { "source": "native_ai_pool", "roles": ["armor", "anti_air"], "min_count": 4, "max_count": 8 },
    "zone": "north_ore",
    "retreat_zone": "main_rally",
    "micro_skill": "micro-pull-low-hp",
    "micro_params": { "retreat_hp_ratio": 0.30, "allow_chase": false },
    "ttl_seconds": 90
  }
  ```

---

## 5. 安全、合规与故障降级设计

1. **严格单机边界**：
   - 仅限本地单机遭遇战使用；启动器与 DLL 在检测到非单机联机大厅/多人会话状态时主动拒绝激活。
2. **合法情报边界（No Maphack）**：
   - 桥接层输出敌方对象前必须过游戏原生迷雾/可见性检查；未通过检查的对象不进入 IPC 帧。
3. **全局急停（E-Stop）语义**：
   - 按下全局急停热键（如 `Ctrl+Shift+Backspace`）或 IPC 断连超过 `1.5 s`：
     - 立即清空 Python 与 DLL 待发送指令队列；
     - 释放所有 `AGENT_LEASE` 归还控制权（默认可配置为归还 `NATIVE_AI` 或切换 `PLAYER` 暂停原生 AI）；
     - **明确告知用户**：已经成功进入游戏引擎执行的移动/攻击命令可能仍会惯性继续，直到新命令覆盖或显式发送 `stop`。
4. **LLM 不可用 / 超时降级**：
   - LLM 请求全程异步，超时（如 `> 8 s`）或网络中断时，**绝不阻塞 L3 正在运行的战术状态机与微操器**；已有任务按规则继续执行或安全撤退，过期未达成的 LLM 计划直接丢弃。
5. **参考项目合规边界**：
   - 严禁未经许可复制无开源许可证仓库（如 `ra3-semiautomatic-plugin`）的源码；所有 C++ Hook、IPC、观测与调度代码均在本仓库内独立编写，第三方通用库（如 MinHook BSD-2-Clause、Dear ImGui MIT）按各自许可证保留声明。

---

## 6. 分阶段开发里程碑与验收标准

| 阶段 | 核心交付物 | 量化验收门禁（Exit Criteria） |
|---|---|---|
| **M0：环境与离线基线校验** | 离线 PE/AOB 预检工具（支持本机 Retail 1.12 含 LAA 与 Steam 1.12）+ 最小 x86 DLL 编译脚本 | 本地 MSVC x86 一键编出 DLL；离线预检工具在目标 `ra3_1.12.game` 上 100% 通过并正确拒绝非 1.12 文件 |
| **M1：三方控制权桥接 + IPC 闭环（不接 LLM）** | 注入器 + 原生 AI 挂载与选组隔离 + 多小队 Lease 拦截 + Named Pipe RPC + Python CLI | 单机遭遇战中，原生 AI 正常运营造兵；CLI 连续 20 次租借小队执行移动/攻击移动并归还，**至少 19/20 观测到位移生效**；全程不改变玩家手控选框，0 次误操作 `PLAYER` 单位；急停 `< 200 ms` 生效 |
| **M2：合法战况快照 + 首批确定性微操** | `GameLogic` 对象枚举（含迷雾过滤、血量、资金/电力）+ `knowledge/vanilla_1.12/` 基础表 + 3 个执行器（守点、残血拉扯、克制集火） | 快照采集单帧 `< 5 ms`、IPC 稳定 `5~10 Hz`；迷雾外敌军 0 泄露；残血拉扯测试中可观测单位在血线阈值附近脱离接敌 |
| **M3：LLM 战略副指挥官 + 动态 Skill 路由** | `skills/{macro,tactics,micro}/` 首批 6～8 个技能 + 元数据路由器 + Pydantic 校验 + 五阶段命令账本 | 自然语言下达“守矿/撤退/转防空/交还运营”等 10 类指令可准确转为结构化任务；歧义或非法指令明确拒答不乱执行；LLM 断网时已有微操不中断 |
| **M4：战后复盘与体验打磨** | 离线复盘器生成 `skills/_candidates/` + 副技能(F)微操扩展 + 轻量状态面板 + 可选语音输入 | 单局完整记录可回溯每条指令的因果链；复盘产出结构化候选 Skill 且经人工确认后可热加载生效 |
