---
id: tactics-defend-ore-harass
layer: tactics
profile: vanilla_1.12
faction: any
phase: [early, mid, late]
tags: [defend, ore, economy, harass, no_chase]
executor: defend_area
params:
  allow_chase: { type: bool, default: false }
  retreat_hp_ratio: { type: float, default: 0.30, min: 0.15, max: 0.55 }
---

## 适用场景
玩家要求守住矿区/分矿，或事件流触发矿区受袭时启用。

## 执行规范
- 从 `NATIVE_AI` 池租借 4~8 个就近战斗单位（优先含防空与反甲混合编成），在目标矿区建立警戒，不离开矿区半径盲目追击。
- 启用 `micro-pull-low-hp` 保护残血高价单位，撤退点固定为主集合点 `main_rally`。
- 威胁解除或租约到期后释放控制权，归还原生 AI 自主补给与巡防。
