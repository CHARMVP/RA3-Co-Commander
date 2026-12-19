"""Tests for offline PE/AOB precheck, KnowledgeBase, and SkillRouter."""

from __future__ import annotations

from pathlib import Path

import precheck_binary
from ra3_cocommander.knowledge import KnowledgeBase
from ra3_cocommander.skills import SkillRouter

REPO_ROOT = Path(__file__).resolve().parents[1]
LOCAL_GAME = Path(
    r"E:\SteamLibrary\steamapps\common\Command and Conquer Red Alert 3\Data\ra3_1.12.game"
)


def test_precheck_fails_closed_on_invalid_and_missing(tmp_path: Path) -> None:
    missing = precheck_binary.verify_binary(tmp_path / "does_not_exist.game")
    assert not missing.passed
    assert missing.build_tag == "missing"

    bogus = tmp_path / "bogus.game"
    bogus.write_bytes(b"NOT_A_PE_FILE" * 64)
    bad = precheck_binary.verify_binary(bogus)
    assert not bad.passed
    assert bad.build_tag == "invalid-pe"


def test_precheck_passes_on_local_ra3_112_if_present() -> None:
    if not LOCAL_GAME.is_file():
        return
    report = precheck_binary.verify_binary(LOCAL_GAME)
    assert report.passed, f"Expected pass, error={report.error}"
    assert report.build_tag == "retail-2009"
    assert len(report.checks) == 15
    assert all(c.passed for c in report.checks)


def test_knowledge_base_loads_and_scores_counters() -> None:
    kb = KnowledgeBase(REPO_ROOT)
    assert "soviet_hammer_tank" in kb.units
    assert kb.native_orders["attack_move"] == 0x215
    assert kb.resolve_zone("north_ore") is not None

    # Against a Bullfrog + Hammer squad, Vindicator should outscore Guardian Tank at equal distance.
    squad = ["soviet_bullfrog", "soviet_hammer_tank"]
    vind_score = kb.target_score(squad, "allied_vindicator", 0.7, 150.0)
    guard_score = kb.target_score(squad, "allied_guardian_tank", 0.7, 150.0)
    assert vind_score > guard_score

    # Verify Chinese/English RA3 slang resolution (slang.yaml).
    assert kb.resolve_unit_slang("PK") == "allied_peacekeeper"
    assert kb.resolve_unit_slang("冷冻") == "allied_cryocopter"
    assert kb.resolve_unit_slang("牛蛙") == "soviet_bullfrog"
    assert kb.resolve_unit_slang("天狗") == "empire_mecha_tengu"
    assert kb.resolve_unit_slang("怎么克制维和轰炸机") == "allied_vindicator"


def test_macro_skills_cover_all_three_factions() -> None:
    router = SkillRouter(REPO_ROOT)
    for faction, expected_id in (
        ("soviet", "macro-soviet-fast-armor"),
        ("allied", "macro-allied-fast-airfield-expand"),
        ("empire", "macro-empire-standard-expand"),
    ):
        loaded = router.route({"economy", "expand"}, faction=faction, max_skills=3)
        assert expected_id in [s.meta.id for s in loaded], f"Missing {expected_id} for {faction}"


def test_skill_router_ignores_candidates_and_enforces_budget(tmp_path: Path) -> None:
    # Copy verified skills into a temp root and place an unverified candidate file.
    for layer in ("macro", "tactics", "micro", "_candidates"):
        (tmp_path / "skills" / layer).mkdir(parents=True)
    for src in (REPO_ROOT / "skills").glob("*/*.md"):
        if src.parent.name != "_candidates":
            (tmp_path / "skills" / src.parent.name / src.name).write_text(
                src.read_text(encoding="utf-8"), encoding="utf-8"
            )
    (tmp_path / "skills" / "_candidates" / "unverified.md").write_text(
        "---\nid: candidate-bad\nlayer: tactics\nprofile: vanilla_1.12\ntags: [air, counter]\n---\nBad skill\n",
        encoding="utf-8",
    )

    router = SkillRouter(tmp_path)
    assert "candidate-bad" not in router.index
    loaded = router.route({"air", "anti_air", "counter", "allied_vindicator"}, faction="soviet", max_skills=3)
    ids = [s.meta.id for s in loaded]
    assert "tactics-counter-allied-air" in ids

    tight = router.route({"air", "counter", "defend", "ore"}, faction="soviet", max_skills=5, max_bytes=450)
    total_bytes = sum(len(s.body.encode("utf-8")) for s in tight)
    assert total_bytes <= 450
