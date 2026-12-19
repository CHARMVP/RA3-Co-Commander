---
id: macro-soviet-fast-armor
layer: macro
profile: vanilla_1.12
faction: soviet
phase: [early, mid]
tags: [economy, armor, native_ai_delegation, hammer_tank, bullfrog, super_reactor, expand, soviet]
params:
  target_refineries: { type: int, default: 4, min: 2, max: 5 }
  retreat_hp_ratio: { type: float, default: 0.30, min: 0.15, max: 0.50 }
  macro_gate_credits_floor: { type: int, default: 600, min: 200, max: 1500 }
---

# 苏联（S）常规运营详案：二矿稳健开局 → 重工/大电铁锤牛蛙集群 → 三/四矿滚雪球

> **Reference**：按 B 站合集 `BV1264y1F7Pf`（P02 S1 / P03 S2 / P07 S6）常规运营主题，结合 RA3 原版 v1.12 机制原创细化。

## 1. 定位与适用场景
- **核心思路**：依托苏联高性价比 T1 陆军与超级反应堆（大电）的平滑攀科曲线，前期守住双矿与矿车，中期用「铁锤 + 牛蛙 + 镰刀/防步」建立无短板正面集群，并稳步扩至 3～4 矿滚雪球转双刃/米格或 T3 重装。
- **适用地图**：全官方 1v1 常规图（陆矿/海矿均适用）；适合对局初期稳健发育、不赌卖本大招。

## 2. 分阶段建筑与经济节奏
### Phase 1：开局侦察与双矿起步（0:00 ～ 2:30，1～2 矿）
1. **建筑顺序**：`电厂 (PowerPlant)` → `兵营 (Barracks)` → `1号矿场 (Refinery)` → `2号矿场 (Refinery)` → 视情况补第 2 座电厂或直接攒钱准备重工。
2. **兵营出兵**：首发 2～3 只**战熊（`soviet_war_bear`）**开图抢视野、驱逐敌方侦察狗/蜻蜓并掩护工程师抢中立油井；随后补 2～4 名**防空步兵（防步，`soviet_flak_trooper`）**站矿区防早期骚扰，矿场必要时补围墙或哨戒炮防小蜘蛛钻矿车。
3. **关键检查点**：双矿稳定运转后，电力保持绿色富余（`power_produced > power_consumed`），绝不因缺电拖慢重工与后续建造速度。

### Phase 2：重工成型与大电攀 T2（2:30 ～ 5:30，2～3 矿）
1. **建筑顺序**：`重工 (WarFactory)` → `超级反应堆/大电 (SuperReactor)` → 扩出 `3号矿场`（可通过 `build_refinery_at_ore` 直接在空闲矿位补拍，或 MCV/起重机前移展开）。
2. **主力配比（重工 + 兵营协同）**：
   - **铁锤坦克（`soviet_hammer_tank`）**：4～6 辆作为正面核心，单挑同级坦克占优，交战残血或收割时开 F **汲取光束（`leech_beam`）**回血并吸取敌方武器；
   - **牛蛙载具（`soviet_bullfrog`）**：2～3 辆全程伴随装甲集群提供机动防空，防止盟军维和/冷冻或帝国天狗白嫖；
   - **镰刀机甲（`soviet_sickle`）**：1～2 辆清理敌方标枪/帽子等反甲步兵。
3. **空权衔接**：大电落地后视对手兵种补 `机场 (Airfield)`，出 2～4 架**米格（`soviet_mig`）**夺制空，再补**双刃直升机（`soviet_twinblade`）**打反甲与多线切矿车。

### Phase 3：四矿扩张与中期决战（5:30+，3～4 矿）
- 守住对手第一波强势期后迅速补齐 `4号矿场`（优先安全陆矿或两栖能护住的海矿）；
- 经济领先后双线出击：主力正面 `rally_and_assault` 压制，小股铁锤/双刃 `flank_harass` 切对手分矿，视战局升级作战实验室出天启/V4 破防。

## 3. 分对手变阵应对
- **vs 苏联（SVS）**：高度防范小蜘蛛钻矿车（矿场旁留 1 镰刀或防步）；侦察到对手裸攀机场时提前补牛蛙 + 米格抢空权。
- **vs 盟军（SVA）**：一旦侦察到盟军**速机场**，优先多补防空步兵与牛蛙护矿，绝不让铁锤脱离防空圈单走；交战集火优先级：`冷冻直升机 > 维和轰炸机 > 守护者`。
- **vs 帝国（SVE）**：铁锤+牛蛙保护分矿防天狗切矿车；若对手重度拉围墙龟缩，可补船厂转阿库拉/无畏远程拔点，或双刃绕墙点杀矿车。

## 4. 常见翻车点与止损
- **翻车点 1（掉矿车/卡电）**：大电未起前被切电厂或掉矿车导致断兵 → 立刻将 `macro_gate` 设为 `hold` 优先补电/补矿车，再切回 `advance`。
- **翻车点 2（装甲脱节追击送光）**：守矿时追出防空圈被空军白吃 → 强制 `allow_chase: false`，残血 `< 30%` 立即后撤维修。

## 5. Co-Commander 三方协同执行清单
- **NATIVE_AI**：默认开启 `macro_gate: advance`，托管电厂/矿场/常规兵营与重工持续补兵。
- **AGENT_LEASE + 底层原语**：
  - 开局派 1～2 只战熊执行 `scout_recon`（自动开**固守模式**不停火、遇强火力斥力绕避）；
  - 分矿空闲时用 `build_refinery_at_ore` 补拍 3/4 矿；
  - 矿区受袭时租借 4～8 个铁锤+牛蛙执行 `defend_area` + `pull_low_hp (0.30)` + `focus_fire` + `secondary_ability_trigger`（铁锤汲取光束）。
- **PLAYER**：保留核心战熊/小蜘蛛精准骚扰、关键建筑前压选址与决战推进拍板。
