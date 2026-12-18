---
id: tactics-counter-allied-air
layer: tactics
profile: vanilla_1.12
faction: soviet
phase: [early, mid]
tags: [counter, air, allied_vindicator, allied_cryocopter, anti_air, bullfrog]
executor: defend_area
params:
  allow_chase: { type: bool, default: false }
  retreat_hp_ratio: { type: float, default: 0.35, min: 0.20, max: 0.55 }
---

## 适用场景
视野内侦察到盟军维和轰炸机或冰冻直升机，且己方矿车或铁锤坦克暴露在防空火力外。

## 反制策略
- 优先租借牛蛙载具、防空步兵或米格战机护卫主力矿区与装甲集群。
- 微操层启用 `micro-focus-fire-priority`，将 `allied_cryocopter` 与 `allied_vindicator` 置于最高集火权重。
- 装甲单位血线低于 35% 时立刻向 `main_rally` 后撤，严禁孤立追击。
