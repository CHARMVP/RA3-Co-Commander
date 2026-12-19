---
id: tactics-scout-avoid-fire
layer: tactics
profile: vanilla_1.12
faction: any
phase: [early, mid, late]
tags: [scout, recon, vision, evade, survival, avoid_fire]
executor: scout_recon
params:
  evade_radius: { type: float, default: 340.0, min: 200.0, max: 600.0 }
  evade_step: { type: float, default: 320.0, min: 150.0, max: 500.0 }
  retreat_hp_ratio: { type: float, default: 0.60, min: 0.30, max: 0.85 }
---

## 适用场景
需要探查敌方开局科技、矿区分布或主力动向，同时最大限度保全侦察单位（战熊、恐怖机器人、军犬、爆发无人机、天狗、牛蛙等）。

## 执行规范
- 仅从 `NATIVE_AI` 池租借 1～2 个高速或两栖/空中侦察单位，不抽调主力。
- **步兵侦察单位无需停火**：进入侦察任务时自动开启 **固守模式（`stance_hold_position` / `Alt+D`）**，允许射程内正常还击但绝不主动追敌进入防御塔火力圈。
- 按预设关键点（中路、分矿、敌方外围）循环巡查；任一可见敌军进入 `evade_radius` 或侦察单位血量跌破 `70%` 时，立刻沿远离敌军质心的斥力向量机动脱离并跳过危险航点绕行。
