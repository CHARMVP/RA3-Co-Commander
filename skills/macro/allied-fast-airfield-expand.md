---
id: macro-allied-fast-airfield-expand
layer: macro
profile: vanilla_1.12
faction: allied
phase: [early, mid]
tags: [economy, air, airfield, vindicator, cryocopter, guardian_tank, expand, allied]
---

# 盟军（A）常用运营套路：速机场压制 + 三/四矿转 T2 冷冻守护

> **Reference**：参考 B 站《红警3基础战术教学》合集 `BV1264y1F7Pf` — P12（A1 运营 AVS 速机场海3陆4）、P13（A2 运营 AVE 裸海3速4矿）、P14（A3 一波 3矿T2冷冻守护一波），<https://www.bilibili.com/video/BV1264y1F7Pf/?p=12>。

## 核心节奏（开局 → 中期）
1. **前期控图与经济起步（1～2 矿）**：
   - 保持标准电厂 → 兵营（出军犬 + 维和步兵 `PK` 抢油井与侦察）→ 双矿场的稳定开局，建筑与常规补兵默认交由 `NATIVE_AI` 托管。
2. **速机场建立制空与骚扰窗口**：
   - 尽早下机场（Airfield），优先产出 2～4 架维和轰炸机（`allied_vindicator`）配合阿波罗（`allied_apollo`）点杀对手关键步兵、矿车或压制开矿节奏。
   - 若地图具备安全海矿，按「海 3 陆 4」顺序扩出三矿与四矿，避免经济断层。
3. **升级 T2 转冷冻 + 守护者主力**：
   - 经济稳定后升二本（T2 许可），补重工生产守护者坦克（`allied_guardian_tank`）与多功能步兵车（IFV），机场补 1～2 架冷冻直升机（`allied_cryocopter`）形成「冷冻控场 + 守护者点杀」的核心推进组合。

## Co-Commander 协同分工建议
- **NATIVE_AI**：维持电厂、矿场、持续补兵与基础基地防卫（`macro_gate: advance`）。
- **AGENT_LEASE**：租借前线守护者/IFV 小队执行守矿或集结推进，配合 `micro-pull-low-hp` 保高价值装甲、`micro-focus-fire-priority` 优先点杀敌方防空与重甲。
- **PLAYER**：随时可手控维和轰炸机精准投弹或冷冻直升机微操（归属 `PLAYER` 的空军绝不被 AI 或 Agent 抢控）。
