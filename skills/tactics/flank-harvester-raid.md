---
id: tactics-flank-harvester-raid
layer: tactics
profile: vanilla_1.12
faction: any
phase: [mid, late]
tags: [flank, harass, raid, harvester, armor, backline]
executor: flank_harass
params:
  flank_offset: { type: float, default: 350.0, min: 150.0, max: 600.0 }
  abort_threat_ratio: { type: float, default: 1.5, min: 1.0, max: 3.0 }
  retreat_hp_ratio: { type: float, default: 0.35, min: 0.15, max: 0.60 }
---

## 适用场景
玩家要求绕后骚扰敌方矿车或脆弱后排单位，同时保留主力与后方基地给原生 AI 运营。

## 执行规范
- 从 `NATIVE_AI` 池租借 3~6 个高机动装甲或两栖单位，先走侧翼航点再切入目标矿区。
- 微操层开启 `micro-focus-fire-priority` 与 `micro-pull-low-hp`，优先点杀矿车与高威胁输出单位。
- 一旦侧翼拦截敌军数量超过我方小队 `abort_threat_ratio` 倍，立即中止突袭并撤回 `main_rally`。
