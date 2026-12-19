---
id: micro-secondary-ability-trigger
layer: micro
profile: vanilla_1.12
faction: any
phase: [early, mid, late]
applies_to: [armor, vehicle, infantry, air]
executor: secondary_ability_trigger
tags: [ability, f_key, leech_beam, nano_deflector, survival, burst]
params:
  defensive_hp_ratio: { type: float, default: 0.45, min: 0.20, max: 0.70 }
  offensive_target_hp_ratio: { type: float, default: 0.65, min: 0.25, max: 0.90 }
  ability_range: { type: float, default: 280.0, min: 120.0, max: 450.0 }
  ability_cooldown_s: { type: float, default: 10.0, min: 3.0, max: 30.0 }
---

## 适用场景
已租借小队接敌且单位具备高收益 F 副技能（如铁锤坦克汲取光束、海啸坦克纳米盾、维和步兵防暴盾、镰刀机甲跳蚤跳跃）。

## 触发规则
- 防御型技能：单位血量跌破 `defensive_hp_ratio` 且射程内存在可见威胁时触发。
- 进攻型技能：单位靠近残血或高价值装甲目标（`<= ability_range`）时触发。
- 严格遵循单单位冷却 `ability_cooldown_s`，避免反复切换打断普攻输出。
