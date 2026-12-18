---
id: micro-pull-low-hp
layer: micro
profile: vanilla_1.12
faction: any
phase: [early, mid, late]
applies_to: [armor, vehicle, infantry, air]
executor: pull_low_hp
tags: [survival, retreat, kite, low_hp]
params:
  retreat_hp_ratio: { type: float, default: 0.30, min: 0.10, max: 0.60 }
  reengage_hp_ratio: { type: float, default: 0.55, min: 0.30, max: 0.90 }
---

## 适用场景
任意被 Agent 租借的高价值单位处于持续火力下，需要保兵减少战损。

## 参数说明
- `retreat_hp_ratio`：血量比例低于该值时向撤退点发一次移动指令（带节流冷却，避免高频打断）。
- `reengage_hp_ratio`：血量恢复至该值以上才允许重新加入进攻/集火。
