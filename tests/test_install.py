"""Quota-free tests for deterministic rendering and transactional installation."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

import pytest

from scripts import install

SOURCE_ROOT = Path(__file__).resolve().parents[1]


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        for path in root.rglob("*")
        if path.is_file()
    }


def _candidate(
    home: Path,
    host: install.Host,
    skill: install.Skill = "gen-plan",
    *,
    adopt: bool = False,
) -> install.Candidate:
    return install.stage_candidate(
        source_root=SOURCE_ROOT,
        host=host,
        skill=skill,
        target=install.target_for(host, home, skill=skill),
        adopt_existing=adopt,
    )


def _all_candidates(home: Path) -> list[install.Candidate]:
    return [_candidate(home, host, skill) for host in install.HOSTS for skill in install.SKILLS]


def test_skill_entrypoints_stay_distinct_and_compact() -> None:
    for skill in install.SKILLS:
        text = (SOURCE_ROOT / "skills" / skill / "SKILL.md").read_text()
        metadata, _ = install._parse_frontmatter(text)
        assert metadata["name"] == skill
        assert len(text.splitlines()) <= 60


def test_render_is_deterministic_and_host_specific(tmp_path: Path) -> None:
    outputs: dict[tuple[str, str], dict[str, install.RenderedFile]] = {}
    digests: set[str] = set()
    for host in install.HOSTS:
        for skill in install.SKILLS:
            target = install.target_for(host, tmp_path, skill=skill)
            files, digest = install.render_files(SOURCE_ROOT, skill, host, target)
            outputs[(host, skill)] = files
            digests.add(digest)
            assert set(files) == set(install.INSTALLED_FILES[skill])
            assert b"{{" not in b"".join(item.content for item in files.values())

    assert len(digests) == 1
    assert b"whenToUse" not in outputs[("kimi", "gen-idea")]["SKILL.md"].content
    assert b"whenToUse" not in outputs[("claude", "gen-idea")]["SKILL.md"].content
    assert b"${KIMI_SKILL_DIR}" in outputs[("kimi", "superman")]["SKILL.md"].content
    assert b"${CLAUDE_SKILL_DIR}" in outputs[("claude", "superman")]["SKILL.md"].content
    codex_target = install.target_for("codex", tmp_path, skill="superman")
    assert str(codex_target).encode() in outputs[("codex", "superman")]["SKILL.md"].content
    template = (SOURCE_ROOT / "skills/gen-plan/assets/plan-template.md").read_bytes()
    assert outputs[("kimi", "gen-plan")]["assets/plan-template.md"].content == template


def test_dry_run_operations_do_not_write(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path, "claude", "gen-idea")
    operations = install.candidate_operations(candidate)
    assert operations
    assert not candidate.target.exists()
    assert {operation["operation"] for operation in operations} == {"add"}
    assert {operation["skill"] for operation in operations} == {"gen-idea"}


def test_install_all_skills_for_all_hosts_and_preserve_unknown_file(tmp_path: Path) -> None:
    candidates = _all_candidates(tmp_path)
    backups = install.install_candidates(candidates, backup_root=tmp_path / "backups")
    assert backups == []

    for candidate in candidates:
        manifest = json.loads((candidate.target / install.MANIFEST_NAME).read_text())
        assert manifest["schema_version"] == install.SCHEMA_VERSION
        assert manifest["target_host"] == candidate.host
        assert manifest["target_skill"] == candidate.skill
        assert {entry["path"] for entry in manifest["owned_files"]} == set(
            install.INSTALLED_FILES[candidate.skill]
        )

    unknown = candidates[0].target / "user-notes.txt"
    unknown.write_text("keep me\n")
    install.install_candidates(
        [_candidate(tmp_path, candidates[0].host, candidates[0].skill)],
        backup_root=tmp_path / "backups",
    )
    assert unknown.read_text() == "keep me\n"


def test_schema_one_gen_plan_is_upgraded_in_place(tmp_path: Path) -> None:
    target = install.target_for("codex", tmp_path)
    old_files = {
        "SKILL.md": b"old skill\n",
        "assets/plan-template.md": b"old template\n",
        "references/reviewers.md": b"old reference\n",
        "scripts/review.py": b"old runner\n",
    }
    for relative, content in old_files.items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    manifest = {
        "schema_version": 1,
        "repository_id": install.REPOSITORY_ID,
        "target_host": "codex",
        "owned_files": [
            {
                "path": relative,
                "mode": 0o755 if relative.endswith(".py") else 0o644,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            for relative, content in old_files.items()
        ],
    }
    (target / install.MANIFEST_NAME).write_text(json.dumps(manifest))

    candidate = _candidate(tmp_path, "codex")
    install.install_candidates([candidate], backup_root=tmp_path / "backups")
    assert (target / "agents/openai.yaml").is_file()
    assert not (target / "references/reviewers.md").exists()
    assert not (target / "scripts/review.py").exists()


def test_legacy_kimi_requires_explicit_adoption_and_creates_backup(tmp_path: Path) -> None:
    target = install.target_for("kimi", tmp_path)
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("legacy skill\n")
    (target / "plan-template.md").write_text("legacy template\n")

    with pytest.raises(install.InstallError, match="--adopt-existing"):
        _candidate(tmp_path, "kimi")

    candidate = _candidate(tmp_path, "kimi", adopt=True)
    backups = install.install_candidates([candidate], backup_root=tmp_path / "backups")
    assert len(backups) == 1
    assert (backups[0] / "SKILL.md").read_text() == "legacy skill\n"
    assert (backups[0] / "plan-template.md").read_text() == "legacy template\n"
    assert not (target / "plan-template.md").exists()
    assert (target / "assets/plan-template.md").is_file()

    restored = install.restore_backup(backups[0], home=tmp_path)
    assert restored == target
    assert (target / "SKILL.md").read_text() == "legacy skill\n"
    assert (target / "plan-template.md").read_text() == "legacy template\n"
    assert not (target / install.MANIFEST_NAME).exists()
    assert not (target / "assets").exists()


def test_manifest_rejects_traversal(tmp_path: Path) -> None:
    target = install.target_for("codex", tmp_path)
    target.mkdir(parents=True)
    manifest = {
        "schema_version": install.SCHEMA_VERSION,
        "repository_id": install.REPOSITORY_ID,
        "target_host": "codex",
        "target_skill": "gen-plan",
        "owned_files": [{"path": "../outside", "mode": 420, "sha256": "x"}],
    }
    (target / install.MANIFEST_NAME).write_text(json.dumps(manifest))
    with pytest.raises(install.InstallError, match="unsafe manifest path"):
        _candidate(tmp_path, "codex")


def test_manifest_rejects_wrong_repository_and_unsupported_owned_path(tmp_path: Path) -> None:
    target = install.target_for("codex", tmp_path)
    target.mkdir(parents=True)
    manifest_path = target / install.MANIFEST_NAME
    manifest = {
        "schema_version": install.SCHEMA_VERSION,
        "repository_id": "other",
        "target_host": "codex",
        "target_skill": "gen-plan",
        "owned_files": [],
    }
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(install.InstallError, match="another repository"):
        _candidate(tmp_path, "codex")

    manifest["repository_id"] = install.REPOSITORY_ID
    manifest["owned_files"] = [{"path": "user.txt", "mode": 420, "sha256": "a" * 64}]
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(install.InstallError, match="unsupported path"):
        _candidate(tmp_path, "codex")


def test_candidate_rejects_symlink_component(tmp_path: Path) -> None:
    target = install.target_for("claude", tmp_path, skill="superman")
    target.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (target / "references").symlink_to(outside, target_is_directory=True)
    with pytest.raises(install.InstallError, match="symlink path component"):
        _candidate(tmp_path, "claude", "superman")


def test_multi_target_failure_rolls_every_target_back(tmp_path: Path) -> None:
    initial = _all_candidates(tmp_path)
    install.install_candidates(initial, backup_root=tmp_path / "backups")
    before = {candidate.target: _snapshot(candidate.target) for candidate in initial}

    candidates = _all_candidates(tmp_path)
    with pytest.raises(install.InstallError, match="rolled back"):
        install.install_candidates(
            candidates,
            backup_root=tmp_path / "backups",
            fail_after_operations=6,
        )

    after = {candidate.target: _snapshot(candidate.target) for candidate in candidates}
    assert after == before


def test_failed_new_install_removes_created_parent_directories(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    candidate = _candidate(home, "claude", "gen-idea")
    with pytest.raises(install.InstallError, match="rolled back"):
        install.install_candidates(
            [candidate],
            backup_root=tmp_path / "backups",
            fail_after_operations=1,
        )
    assert not (home / ".claude").exists()


def test_installed_modes_and_manifest_are_stable(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path, "codex", "superman")
    install.install_candidates([candidate], backup_root=tmp_path / "backups")
    assert stat.S_IMODE((candidate.target / "SKILL.md").stat().st_mode) == 0o644
    assert stat.S_IMODE((candidate.target / "scripts/review.py").stat().st_mode) == 0o755
    assert install.candidate_operations(_candidate(tmp_path, "codex", "superman")) == []
