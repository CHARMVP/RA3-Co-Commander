# RA3 Co-Commander

An AI Co-Commander for **Command & Conquer: Red Alert 3** — you issue high-level tactical orders, and it handles execution and micro-management.

## Vision

- **High-Level Command Interface**: Accept player orders (e.g., voice, text, or hotkey commands) during gameplay.
- **Tactical Execution & Micro**: Translate strategic intent into unit control, positioning, ability usage, and base/production management.

## Getting Started

> Project setup and architecture are currently in progress.

## Documentation

- [v1 System Design (Vanilla 1.12)](./doc/design.md)
- [Technical Feasibility Verification (Vanilla 1.12)](./doc/feasibility.md)

## References

> Listed below are external projects and documentation referenced during design and technical feasibility research. References indicate architectural or technical study only; no third-party source code or game assets are bundled without explicit license compliance.

- [ra3-semiautomatic-plugin](https://github.com/YURI-PR1ME/ra3-semiautomatic-plugin) — Architectural reference for native skirmish AI attachment, private selection isolation, per-unit/building delegation, and production ownership inheritance on RA3 v1.12 (ideas only; no source code or binaries reused).
- [Ra3-Copilot](https://github.com/ProbiusOfficial/Ra3-Copilot) — Technical reference for RA3 v1.12 in-process object layout (`Thing`, `AIUpdate`), player/economy offsets, and external agent bridge patterns (ideas only; no source code reused).
- [Tacticore](https://github.com/RA3-Remix-AI/Tacticore) — Architectural reference for hierarchical LLM macro command, bounded prompt budgets, multi-stage command ledger (`proposed -> validated -> accepted -> observed_effect -> feedback`), and safe stop/handback verification.
- [RA3 Mod SDK (ModDB)](https://www.moddb.com/games/cc-red-alert-3/downloads/ra3-mod-sdk) & [RA3 World Builder (C&C Labs)](https://www.cnclabs.com/maps/redalert3/worldbuilder/) — Official modding and map-scripting resources referenced to confirm runtime interface boundaries.
