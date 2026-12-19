---
id: macro-economy-power-recovery
layer: macro
profile: vanilla_1.12
faction: any
phase: [early, mid, late]
tags: [economy, power, low_power, ore, macro_gate, recovery]
params:
  hold_credits_threshold: { type: int, default: 800, min: 200, max: 2000 }
---

## 适用场景
己方电力不足（`power_consumed > power_produced`）或矿区遭骚扰导致资金低于警戒线，需要防止原生 AI 盲目耗光资金或卡死建筑队列。

## 托管策略
- 发现矿区受袭时优先租借就近防空/装甲单位建立守矿租约，不撤空矿区防线。
- 当资金极低或玩家要求蓄力攀科技时，通过 `set_macro_policy` 将 `macro_gate` 设为 `hold`，待电力与经济恢复后再切回 `advance`。
