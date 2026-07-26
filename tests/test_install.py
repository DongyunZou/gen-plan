"""Quota-free tests for deterministic rendering and transactional installation."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from scripts import install

SOURCE_ROOT = Path(__file__).resolve().parents[1]


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(root)): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        for path in root.rglob("*")
        if path.is_file()
    }


def _candidate(home: Path, host: install.Host, *, adopt: bool = False) -> install.Candidate:
    return install.stage_candidate(
        source_root=SOURCE_ROOT,
        host=host,
        target=install.target_for(host, home),
        adopt_existing=adopt,
    )


def test_render_is_deterministic_and_host_specific(tmp_path: Path) -> None:
    outputs: dict[str, dict[str, install.RenderedFile]] = {}
    digests: set[str] = set()
    for host in install.HOSTS:
        target = install.target_for(host, tmp_path)
        files, digest = install.render_files(SOURCE_ROOT, host, target)
        outputs[host] = files
        digests.add(digest)
        assert set(files) == set(install.INSTALLED_FILES)
        assert b"{{" not in b"".join(item.content for item in files.values())

    assert len(digests) == 1
    assert b"whenToUse" in outputs["kimi"]["SKILL.md"].content
    assert b"whenToUse" not in outputs["claude"]["SKILL.md"].content
    assert b"${KIMI_SKILL_DIR}" in outputs["kimi"]["SKILL.md"].content
    assert b"${CLAUDE_SKILL_DIR}" in outputs["claude"]["SKILL.md"].content
    assert (
        str(install.target_for("codex", tmp_path)).encode() in outputs["codex"]["SKILL.md"].content
    )
    template = (SOURCE_ROOT / "assets" / "plan-template.md").read_bytes()
    assert outputs["kimi"]["assets/plan-template.md"].content == template


def test_dry_run_operations_do_not_write(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path, "claude")
    operations = install.candidate_operations(candidate)
    assert operations
    assert not candidate.target.exists()
    assert {operation["operation"] for operation in operations} == {"add"}


def test_install_all_targets_and_preserve_unknown_file(tmp_path: Path) -> None:
    candidates = [_candidate(tmp_path, host) for host in install.HOSTS]
    backups = install.install_candidates(candidates, backup_root=tmp_path / "backups")
    assert backups == []

    for candidate in candidates:
        manifest = json.loads((candidate.target / install.MANIFEST_NAME).read_text())
        assert manifest["schema_version"] == 1
        assert manifest["target_host"] == candidate.host
        assert {entry["path"] for entry in manifest["owned_files"]} == set(install.INSTALLED_FILES)

    unknown = candidates[0].target / "user-notes.txt"
    unknown.write_text("keep me\n")
    updated = _candidate(tmp_path, "kimi")
    install.install_candidates([updated], backup_root=tmp_path / "backups")
    assert unknown.read_text() == "keep me\n"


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
    assert (target / "assets" / "plan-template.md").is_file()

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
        "schema_version": 1,
        "repository_id": "gen-plan",
        "target_host": "codex",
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
        "schema_version": 1,
        "repository_id": "other",
        "target_host": "codex",
        "owned_files": [],
    }
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(install.InstallError, match="another repository"):
        _candidate(tmp_path, "codex")

    manifest["repository_id"] = "gen-plan"
    manifest["owned_files"] = [{"path": "user.txt", "mode": 420, "sha256": "a" * 64}]
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(install.InstallError, match="unsupported path"):
        _candidate(tmp_path, "codex")


def test_candidate_rejects_symlink_component(tmp_path: Path) -> None:
    target = install.target_for("claude", tmp_path)
    target.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (target / "references").symlink_to(outside, target_is_directory=True)
    with pytest.raises(install.InstallError, match="symlink path component"):
        _candidate(tmp_path, "claude")


def test_multi_target_failure_rolls_every_target_back(tmp_path: Path) -> None:
    initial = [_candidate(tmp_path, host) for host in install.HOSTS]
    install.install_candidates(initial, backup_root=tmp_path / "backups")
    before = {host: _snapshot(install.target_for(host, tmp_path)) for host in install.HOSTS}

    candidates = [_candidate(tmp_path, host) for host in install.HOSTS]
    with pytest.raises(install.InstallError, match="rolled back"):
        install.install_candidates(
            candidates,
            backup_root=tmp_path / "backups",
            fail_after_operations=len(install.INSTALLED_FILES) + 2,
        )

    after = {host: _snapshot(install.target_for(host, tmp_path)) for host in install.HOSTS}
    assert after == before


def test_failed_new_install_removes_created_parent_directories(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    candidate = _candidate(home, "claude")
    with pytest.raises(install.InstallError, match="rolled back"):
        install.install_candidates(
            [candidate],
            backup_root=tmp_path / "backups",
            fail_after_operations=1,
        )
    assert not (home / ".claude").exists()


def test_installed_modes_and_manifest_are_stable(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path, "codex")
    install.install_candidates([candidate], backup_root=tmp_path / "backups")
    assert stat.S_IMODE((candidate.target / "SKILL.md").stat().st_mode) == 0o644
    assert stat.S_IMODE((candidate.target / "scripts" / "review.py").stat().st_mode) == 0o755
    assert install.candidate_operations(_candidate(tmp_path, "codex")) == []
