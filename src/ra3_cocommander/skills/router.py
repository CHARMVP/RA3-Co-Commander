"""Metadata-indexed on-demand Skill router with strict prompt byte budget."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class SkillMetadata:
    id: str
    layer: str  # macro | tactics | micro
    profile: str
    faction: str
    phase: tuple[str, ...]
    tags: tuple[str, ...]
    executor: str | None
    params: dict[str, Any]
    path: Path


@dataclass(frozen=True)
class LoadedSkill:
    meta: SkillMetadata
    body: str
    score: float


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return {}, text
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            fm_raw = "\n".join(lines[1:idx])
            body = "\n".join(lines[idx + 1 :]).strip()
            data = yaml.safe_load(fm_raw) or {}
            return (data if isinstance(data, dict) else {}), body
    return {}, text


class SkillRouter:
    """Indexes only verified skills/{macro,tactics,micro}/ frontmatter and loads Top-K bodies on demand."""

    VERIFIED_LAYERS = ("macro", "tactics", "micro")

    def __init__(self, repo_root: Path, profile: str = "vanilla_1.12") -> None:
        self.repo_root = Path(repo_root)
        self.profile = profile
        self.index: dict[str, SkillMetadata] = {}
        self.reload()

    def reload(self) -> None:
        self.index.clear()
        skills_dir = self.repo_root / "skills"
        for layer in self.VERIFIED_LAYERS:
            layer_dir = skills_dir / layer
            if not layer_dir.is_dir():
                continue
            for md_path in sorted(layer_dir.glob("*.md")):
                fm, _ = _split_frontmatter(md_path.read_text(encoding="utf-8"))
                sid = str(fm.get("id") or md_path.stem)
                sprofile = str(fm.get("profile") or self.profile)
                if sprofile != self.profile:
                    continue
                phase_raw = fm.get("phase") or ()
                if isinstance(phase_raw, str):
                    phase_raw = [phase_raw]
                tags_raw = fm.get("tags") or ()
                meta = SkillMetadata(
                    id=sid,
                    layer=str(fm.get("layer") or layer),
                    profile=sprofile,
                    faction=str(fm.get("faction") or "any"),
                    phase=tuple(str(p) for p in phase_raw),
                    tags=tuple(str(t).lower() for t in tags_raw),
                    executor=str(fm["executor"]) if fm.get("executor") else None,
                    params=dict(fm.get("params") or {}),
                    path=md_path,
                )
                self.index[meta.id] = meta

    def route(
        self,
        query_tags: set[str] | list[str],
        *,
        faction: str = "soviet",
        phase: str = "mid",
        max_skills: int = 3,
        max_bytes: int = 12288,
    ) -> list[LoadedSkill]:
        qtags = {t.lower() for t in query_tags}
        scored: list[tuple[float, SkillMetadata]] = []
        for meta in self.index.values():
            if meta.faction not in ("any", faction):
                continue
            score = 0.0
            if meta.faction == faction:
                score += 1.5
            if not meta.phase or phase in meta.phase:
                score += 1.0
            overlap = qtags.intersection(meta.tags)
            score += 4.0 * len(overlap)
            if meta.id.lower() in qtags:
                score += 6.0
            if overlap or meta.layer == "macro":
                scored.append((score, meta))

        scored.sort(key=lambda item: (-item[0], item[1].id))
        loaded: list[LoadedSkill] = []
        used_bytes = 0
        for score, meta in scored:
            if len(loaded) >= max_skills:
                break
            _, body = _split_frontmatter(meta.path.read_text(encoding="utf-8"))
            chunk_bytes = len(body.encode("utf-8")) + len(meta.id.encode("utf-8")) + 64
            if used_bytes + chunk_bytes > max_bytes:
                continue
            loaded.append(LoadedSkill(meta=meta, body=body, score=score))
            used_bytes += chunk_bytes
        return loaded
