---
id: micro-focus-fire-priority
layer: micro
profile: vanilla_1.12
faction: any
phase: [early, mid, late]
applies_to: [armor, vehicle, anti_air, air]
executor: focus_fire
tags: [focus_fire, counter, target_selection, burst]
params:
  low_hp_bonus: { type: float, default: 30.0, min: 0.0, max: 60.0 }
  max_engage_distance: { type: float, default: 420.0, min: 150.0, max: 800.0 }
---

## 适用场景
小队进入交战距离且视野内存在多个敌方目标，需要快速点杀高价值/克制目标而非分散火力。

## 决策依据
- 结合 `knowledge/vanilla_1.12/counters.yaml` 的 `base_target_priority`、克制加成与敌方残血斩杀权重计算得分。
- 仅对**当前合法视野内**敌方活体对象发令，不对迷雾内过期记忆目标强行攻击。
