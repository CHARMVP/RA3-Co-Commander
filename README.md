# RA3 Co-Commander

An AI Co-Commander for **Command & Conquer: Red Alert 3** — you issue high-level tactical orders, and it handles execution and micro-management.

## Vision

- **High-Level Command Interface**: Accept player orders (e.g., voice, text, or hotkey commands) during gameplay.
- **Tactical Execution & Micro**: Translate strategic intent into unit control, positioning, ability usage, and base/production management.

## Getting Started

### 1. Precheck your Vanilla RA3 v1.12 binary (Fail-Closed)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe tools\precheck_binary.py --game "<path-to>\Data\ra3_1.12.game"
```

### 2. Build x86 Native Bridge, Injector & Simulator (MSVC x86)

```powershell
cmd /c native\build.bat
.\native\build\native_tests.exe --game "<path-to>\Data\ra3_1.12.game"
```

### 3. Run End-to-End Tests & Interactive Co-Commander CLI / Desktop Panel

```powershell
.\.venv\Scripts\python.exe -m pytest -v

# Try continuous 10 Hz async console or desktop E-Stop panel against the x86 bridge simulator:
.\native\build\ra3_bridge_sim.exe
# In another terminal:
.\.venv\Scripts\ra3-cocommander.exe run --pipe \\.\pipe\RA3CoCommander.sim
# Or launch the always-on-top status & E-Stop desktop panel:
.\.venv\Scripts\ra3-cocommander.exe panel --pipe \\.\pipe\RA3CoCommander.sim
```

## Documentation

- [v1 System Design (Vanilla 1.12)](./doc/design.md)
- [Technical Feasibility Verification (Vanilla 1.12)](./doc/feasibility.md)

## References

> Listed below are external projects and documentation referenced during design and technical feasibility research. References indicate architectural or technical study only; no third-party source code or game assets are bundled without explicit license compliance.

- [ra3-semiautomatic-plugin](https://github.com/YURI-PR1ME/ra3-semiautomatic-plugin) — Architectural reference for native skirmish AI attachment, private selection isolation, per-unit/building delegation, and production ownership inheritance on RA3 v1.12 (ideas only; no source code or binaries reused).
- [Ra3-Copilot](https://github.com/ProbiusOfficial/Ra3-Copilot) — Technical reference for RA3 v1.12 in-process object layout (`Thing`, `AIUpdate`), player/economy offsets, and external agent bridge patterns (ideas only; no source code reused).
- [Tacticore](https://github.com/RA3-Remix-AI/Tacticore) — Architectural reference for hierarchical LLM macro command, bounded prompt budgets, multi-stage command ledger (`proposed -> validated -> accepted -> observed_effect -> feedback`), and safe stop/handback verification.
- [RA3 Mod SDK (ModDB)](https://www.moddb.com/games/cc-red-alert-3/downloads/ra3-mod-sdk) & [RA3 World Builder (C&C Labs)](https://www.cnclabs.com/maps/redalert3/worldbuilder/) — Official modding and map-scripting resources referenced to confirm runtime interface boundaries.
- [【视频合集】数十套战术系统教学，带你快速入门红警3对战（BV1264y1F7Pf）](https://www.bilibili.com/video/BV1264y1F7Pf/) — 32-episode Vanilla RA3 v1.12 1v1 tactical guide by `@美凌格IFV` / 决胜讲坛制作组 (plus companion Bilibili columns `cv7306876`, `cv7707358`, `cv8479523`, `cv50513203`), archived as raw index in [knowledge/raw_sources/](./knowledge/raw_sources/) and referenced for Chinese RA3 slang ([slang.yaml](./knowledge/vanilla_1.12/slang.yaml)) and baseline Soviet/Allied/Empire macro skills.
