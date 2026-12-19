---
id: macro-empire-standard-expand
layer: macro
profile: vanilla_1.12
faction: empire
phase: [early, mid]
tags: [economy, tengu, vx, tsunami, wall, expand, harass, empire]
---

# 帝国（E）常用运营套路：拉围墙稳开三/四矿 + 天狗控图转 VX/海啸

> **Reference**：参考 B 站《红警3基础战术教学》合集 `BV1264y1F7Pf` — P24（E2 运营 EVS 常规4矿运营思路）、P25（E3 运营 EVS 大图三矿开局）、P30（E8 运营 EVS 小图2矿压制），<https://www.bilibili.com/video/BV1264y1F7Pf/?p=24>。

## 核心节奏（开局 → 中期）
1. **前期侦察与纳米核心展开（1～2 矿 + 围墙保护）**：
   - 电厂核心 → 兵营核心（爆发无人机「蜻蜓」侦察 + 帝国武士/坦克杀手「帽子」防前期压制）→ 双矿核心展开，并对关键矿场及时拉围墙，防敌方蜘蛛/步兵/骚扰切矿车。
2. **机甲工厂出天狗建立机动优势**：
   - 下重工（Mecha Bay）量产机甲天狗（`empire_mecha_tengu`），利用陆空变形的高机动性控图、反侦察并骚扰对手分矿矿车；遇到强火力拦截立刻变空撤离，不硬换兵。
3. **稳开三/四矿并升 T2 转 VX + 海啸**：
   - 借助天狗牵制安全送出三矿/四矿核心，重工升 T2 后混编打击者-VX（反装甲/防空）与海啸坦克（`empire_tsunami_tank`，残血开纳米盾保兵），形成多线机动压制或正面决战兵力。

## Co-Commander 协同分工建议
- **NATIVE_AI**：托管主基地核心生产、电厂/矿场基建与后方常规防守（`macro_gate: advance`）。
- **AGENT_LEASE**：租借 4～6 个天狗或海啸小队执行 `flank_harass`（绕后切矿车，遇强拦截自动撤回）或 `defend_area`（守分矿），配合 `micro-pull-low-hp` 与 `micro-secondary-ability-trigger`（海啸开盾）。
- **PLAYER**：专注于高收益多线纳米核心部署与天狗/VX 陆空形态切换。
