---
id: macro-soviet-fast-armor
layer: macro
profile: vanilla_1.12
faction: soviet
phase: [early, mid]
tags: [economy, armor, native_ai_delegation, hammer_tank, bullfrog, super_reactor, expand, soviet]
---

# 苏联（S）常用运营套路：二矿稳健开局 → 重工/大电转铁锤+牛蛙防空，视情速三/四矿

> **Reference**：参考 B 站《红警3基础战术教学》合集 `BV1264y1F7Pf` — P02（S1 运营 SVS T1速4矿防守运营）、P03（S2 运营 SVE 标准流程）、P07（S6 运营 SVS 二矿大电运营），<https://www.bilibili.com/video/BV1264y1F7Pf/?p=2>。

## 核心节奏（开局 → 中期）
1. **前期控图与稳健双矿（1～2 矿）**：
   - 标准电厂 → 兵营（出战熊抢侦察/压制敌狗 + 防空步兵「防步」防早期骚扰）→ 双矿场起步，主基地与常规建筑/采矿默认由 `NATIVE_AI` 托管。
2. **重工（或船厂）+ 大电建立中坚装甲防线**：
   - 补重工（War Factory）生产镰刀机甲清步兵、铁锤坦克（`soviet_hammer_tank`）与牛蛙载具（`soviet_bullfrog`）构建反甲+防空混合集群；视经济与对抗节奏补超级反应堆（大电）攀二本出双刃直升机（`soviet_twinblade`）与米格（`soviet_mig`）。
3. **防守稳住后扩三/四矿滚雪球**：
   - 守住敌方前期骚扰后顺势扩出三矿/四矿，维持 `macro_gate: advance` 持续滚兵。

## Co-Commander 协同分工建议
- **NATIVE_AI**：保持主基地、电厂、矿场、兵营、车厂托管运营，保障持续采矿与常规补兵。
- **AGENT_LEASE**：保留 4～8 辆铁锤坦克 + 牛蛙作为机动租借池，执行守矿或前线集结推进；若侦察到敌方早期机场（维和轰炸机/冷冻直升机），优先租借牛蛙/防步/米格掩护矿区，避免装甲脱离防空圈单走。
- **PLAYER**：随时可手控战熊、恐怖机器人（蜘蛛）骚扰或铁锤汲取光束微操。
