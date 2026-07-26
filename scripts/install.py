#!/usr/bin/env python3
"""Render and transactionally install the planning skills for three hosts."""

from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import json
import os
import stat
import struct
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

Host = Literal["kimi", "claude", "codex"]
Skill = Literal["gen-idea", "gen-plan", "superman"]

HOSTS: tuple[Host, ...] = ("kimi", "claude", "codex")
SKILLS: tuple[Skill, ...] = ("gen-idea", "gen-plan", "superman")
REPOSITORY_ID = "gen-plan"
SCHEMA_VERSION = 2
MANIFEST_NAME = ".gen-plan-manifest.json"
SOURCE_FILES: dict[str, int] = {
    "skills/gen-idea/SKILL.md": 0o644,
    "skills/gen-idea/agents/openai.yaml": 0o644,
    "skills/gen-idea/assets/spec-template.md": 0o644,
    "skills/gen-plan/SKILL.md": 0o644,
    "skills/gen-plan/agents/openai.yaml": 0o644,
    "skills/gen-plan/assets/plan-template.md": 0o644,
    "skills/superman/SKILL.md": 0o644,
    "skills/superman/agents/openai.yaml": 0o644,
    "skills/superman/references/reviewers.md": 0o644,
    "skills/superman/scripts/review.py": 0o755,
    "scripts/install.py": 0o755,
}
SKILL_LAYOUT: dict[Skill, dict[str, str]] = {
    "gen-idea": {
        "SKILL.md": "skills/gen-idea/SKILL.md",
        "agents/openai.yaml": "skills/gen-idea/agents/openai.yaml",
        "assets/spec-template.md": "skills/gen-idea/assets/spec-template.md",
    },
    "gen-plan": {
        "SKILL.md": "skills/gen-plan/SKILL.md",
        "agents/openai.yaml": "skills/gen-plan/agents/openai.yaml",
        "assets/plan-template.md": "skills/gen-plan/assets/plan-template.md",
    },
    "superman": {
        "SKILL.md": "skills/superman/SKILL.md",
        "agents/openai.yaml": "skills/superman/agents/openai.yaml",
        "references/reviewers.md": "skills/superman/references/reviewers.md",
        "scripts/review.py": "skills/superman/scripts/review.py",
    },
}
INSTALLED_FILES: dict[Skill, frozenset[str]] = {
    skill: frozenset(layout) for skill, layout in SKILL_LAYOUT.items()
}
LEGACY_GEN_PLAN_FILES = frozenset(
    {"SKILL.md", "assets/plan-template.md", "references/reviewers.md", "scripts/review.py"}
)
LEGACY_KIMI_PATHS = frozenset({"SKILL.md", "plan-template.md"})
TOKEN_SKILL_DIR = "{" * 2 + "SKILL_DIR" + "}" * 2
TOKEN_HOST = "{" * 2 + "HOST" + "}" * 2
TOKEN_OPEN = b"{" * 2
TOKEN_CLOSE = b"}" * 2


class InstallError(RuntimeError):
    """Raised when installation cannot proceed safely."""


@dataclass(frozen=True)
class RenderedFile:
    """One candidate file."""

    content: bytes
    mode: int


@dataclass(frozen=True)
class Candidate:
    """Rendered target and its current ownership state."""

    host: Host
    skill: Skill
    target: Path
    files: dict[str, RenderedFile]
    manifest: bytes
    old_owned: frozenset[str]
    adopted_legacy: frozenset[str]
    source_digest: str


@dataclass(frozen=True)
class FileState:
    """Original state for rollback."""

    exists: bool
    content: bytes = b""
    mode: int = 0


@dataclass(frozen=True)
class TargetSnapshot:
    """Files and directory existence captured before a commit."""

    files: dict[Path, FileState]
    directories: dict[Path, bool]


def _canonical_source_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _source_digest(source_root: Path) -> str:
    digest = hashlib.sha256()
    for relative in sorted(SOURCE_FILES, key=lambda value: value.encode("utf-8")):
        path_bytes = relative.encode("utf-8")
        content = (source_root / relative).read_bytes()
        mode = SOURCE_FILES[relative]
        digest.update(struct.pack(">I", len(path_bytes)))
        digest.update(path_bytes)
        digest.update(struct.pack(">I", mode))
        digest.update(struct.pack(">Q", len(content)))
        digest.update(content)
    return digest.hexdigest()


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise InstallError("SKILL.md is missing YAML frontmatter")
    try:
        closing = next(
            index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"
        )
    except StopIteration as error:
        raise InstallError("SKILL.md has unterminated YAML frontmatter") from error
    metadata: dict[str, str] = {}
    for line in lines[1:closing]:
        key, separator, raw_value = line.partition(":")
        if not separator:
            raise InstallError(f"unsupported frontmatter line: {line.rstrip()}")
        value = raw_value.strip()
        if value.startswith('"'):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as error:
                raise InstallError(f"invalid quoted frontmatter value for {key}") from error
            if not isinstance(parsed, str):
                raise InstallError(f"frontmatter {key} must be a string")
            value = parsed
        metadata[key.strip()] = value
    return metadata, "".join(lines[closing + 1 :]).lstrip("\n")


def _yaml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _skill_dir_token(host: Host, target: Path) -> str:
    if host == "kimi":
        return "${KIMI_SKILL_DIR}"
    if host == "claude":
        return "${CLAUDE_SKILL_DIR}"
    return str(target.resolve())


def _generated_banner(source_digest: str, comment: str = "markdown") -> str:
    message = f"GENERATED by {REPOSITORY_ID} source {source_digest}; do not edit"
    return f"<!-- {message}. -->\n\n" if comment == "markdown" else f"# {message}.\n"


def _render_skill(source: bytes, host: Host, target: Path, source_digest: str) -> bytes:
    text = source.decode("utf-8")
    metadata, body = _parse_frontmatter(text)
    if set(metadata) != {"name", "description"}:
        raise InstallError("canonical SKILL.md frontmatter must contain only name and description")
    rendered_metadata = {
        "name": metadata["name"],
        "description": metadata["description"],
    }
    frontmatter = ["---"]
    frontmatter.extend(f"{key}: {_yaml_string(value)}" for key, value in rendered_metadata.items())
    frontmatter.append("---")
    rendered_body = body.replace(TOKEN_SKILL_DIR, _skill_dir_token(host, target))
    rendered_body = rendered_body.replace(TOKEN_HOST, host)
    rendered = "\n".join(frontmatter) + "\n\n" + _generated_banner(source_digest) + rendered_body
    return rendered.encode("utf-8")


def _render_text(source: bytes, source_digest: str) -> bytes:
    return (_generated_banner(source_digest) + source.decode("utf-8")).encode("utf-8")


def _render_script(source: bytes, source_digest: str) -> bytes:
    text = source.decode("utf-8")
    banner = _generated_banner(source_digest, comment="python")
    if text.startswith("#!"):
        first, separator, remainder = text.partition("\n")
        return f"{first}{separator}{banner}{remainder}".encode()
    return (banner + text).encode("utf-8")


def render_files(
    source_root: Path, skill: Skill, host: Host, target: Path
) -> tuple[dict[str, RenderedFile], str]:
    """Render the exact installed file set for one skill and host."""
    digest = _source_digest(source_root)
    result: dict[str, RenderedFile] = {}
    for relative, source_relative in sorted(SKILL_LAYOUT[skill].items()):
        mode = SOURCE_FILES[source_relative]
        source = (source_root / source_relative).read_bytes()
        if relative == "SKILL.md":
            content = _render_skill(source, host, target, digest)
        elif relative.startswith("assets/") or relative == "agents/openai.yaml":
            content = source
        elif relative.endswith(".py"):
            content = _render_script(source, digest)
        else:
            content = _render_text(source, digest)
        if TOKEN_OPEN in content or TOKEN_CLOSE in content:
            raise InstallError(f"unresolved template token in {relative}")
        result[relative] = RenderedFile(content=content, mode=mode)
    _validate_frontmatter(result["SKILL.md"].content, host)
    return result, digest


def _validate_frontmatter(content: bytes, host: Host) -> None:
    metadata, _ = _parse_frontmatter(content.decode("utf-8"))
    allowed = {"name", "description"}
    if set(metadata) != allowed:
        raise InstallError(f"invalid {host} frontmatter keys: {sorted(metadata)}")


def _file_digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _manifest_bytes(
    host: Host, skill: Skill, files: Mapping[str, RenderedFile], source_digest: str
) -> bytes:
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "repository_id": REPOSITORY_ID,
        "source_digest": source_digest,
        "target_host": host,
        "target_skill": skill,
        "owned_files": [
            {
                "path": relative,
                "sha256": _file_digest(files[relative].content),
                "mode": files[relative].mode,
            }
            for relative in sorted(files)
        ],
    }
    return json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=True).encode("utf-8") + b"\n"


def _safe_relative(value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise InstallError(f"unsafe manifest path: {value}")
    normalized = path.as_posix()
    if normalized != value:
        raise InstallError(f"non-normalized manifest path: {value}")
    return normalized


def _load_manifest(
    target: Path, expected_host: Host, expected_skill: Skill
) -> tuple[frozenset[str], dict[str, Any] | None]:
    path = target / MANIFEST_NAME
    if not path.exists():
        return frozenset(), None
    if path.is_symlink() or not path.is_file():
        raise InstallError(f"unsafe manifest file: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InstallError(f"cannot parse manifest {path}: {error}") from error
    if not isinstance(raw, dict) or raw.get("schema_version") not in {1, SCHEMA_VERSION}:
        raise InstallError(f"unsupported manifest schema: {path}")
    if raw.get("repository_id") != REPOSITORY_ID:
        raise InstallError(f"manifest belongs to another repository: {path}")
    if raw.get("target_host") != expected_host:
        raise InstallError(f"manifest host does not match {expected_host}: {path}")
    if raw.get("schema_version") == 1:
        if expected_skill != "gen-plan":
            raise InstallError(f"legacy manifest cannot manage {expected_skill}: {path}")
    elif raw.get("target_skill") != expected_skill:
        raise InstallError(f"manifest skill does not match {expected_skill}: {path}")
    owned_raw = raw.get("owned_files")
    if not isinstance(owned_raw, list):
        raise InstallError(f"manifest owned_files must be a list: {path}")
    owned: set[str] = set()
    for entry in owned_raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise InstallError(f"invalid manifest entry: {path}")
        relative = _safe_relative(entry["path"])
        allowed = set(INSTALLED_FILES[expected_skill])
        if expected_skill == "gen-plan":
            allowed.update(LEGACY_GEN_PLAN_FILES)
        if relative not in allowed:
            raise InstallError(f"manifest claims an unsupported path: {relative}")
        digest = entry.get("sha256")
        mode = entry.get("mode")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
            or mode not in {0o644, 0o755}
        ):
            raise InstallError(f"invalid manifest metadata for: {relative}")
        owned.add(relative)
    return frozenset(owned), raw


def target_for(
    host: Host,
    home: Path,
    codex_home: Path | None = None,
    skill: Skill = "gen-plan",
) -> Path:
    """Resolve the installation directory for a host."""
    if host == "kimi":
        return home / ".kimi-code" / "skills" / skill
    if host == "claude":
        return home / ".claude" / "skills" / skill
    return (codex_home or home / ".codex") / "skills" / skill


def _assert_no_symlink_components(path: Path) -> None:
    current = Path(path.anchor)
    for component in path.parts[1:]:
        current /= component
        if current.is_symlink():
            raise InstallError(f"refusing symlink path component: {current}")


def _assert_candidate_collision_safe(
    target: Path,
    candidate_paths: set[str],
    old_owned: frozenset[str],
    adopted_legacy: frozenset[str],
) -> None:
    for relative in candidate_paths:
        destination = target / relative
        _assert_no_symlink_components(destination)
        if destination.exists() and destination.is_dir():
            raise InstallError(f"candidate path collides with a directory: {destination}")
        if destination.exists() and relative not in old_owned and relative not in adopted_legacy:
            raise InstallError(f"candidate path is an unowned existing file: {destination}")


def stage_candidate(
    *,
    source_root: Path,
    host: Host,
    skill: Skill,
    target: Path,
    adopt_existing: bool,
) -> Candidate:
    """Render and validate one target without writing it."""
    _assert_no_symlink_components(target)
    old_owned, old_manifest = _load_manifest(target, host, skill)
    adopted: frozenset[str] = frozenset()
    if old_manifest is None and target.exists() and skill == "gen-plan":
        legacy_present = frozenset(
            relative for relative in LEGACY_KIMI_PATHS if (target / relative).exists()
        )
        if legacy_present:
            if host != "kimi" or not adopt_existing:
                raise InstallError(
                    f"unmanifested legacy installation requires --adopt-existing: {target}"
                )
            for relative in legacy_present:
                legacy = target / relative
                if legacy.is_symlink() or not legacy.is_file():
                    raise InstallError(f"unsafe legacy path: {legacy}")
            adopted = legacy_present

    files, source_digest = render_files(source_root, skill, host, target)
    _assert_candidate_collision_safe(target, set(files), old_owned, adopted)
    return Candidate(
        host=host,
        skill=skill,
        target=target,
        files=files,
        manifest=_manifest_bytes(host, skill, files, source_digest),
        old_owned=old_owned,
        adopted_legacy=adopted,
        source_digest=source_digest,
    )


def _unified_diff(old: bytes, new: bytes, relative: str) -> str | None:
    try:
        old_text = old.decode("utf-8").splitlines(keepends=True)
        new_text = new.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return None
    return "".join(
        difflib.unified_diff(old_text, new_text, fromfile=f"a/{relative}", tofile=f"b/{relative}")
    )


def candidate_operations(candidate: Candidate) -> list[dict[str, Any]]:
    """Return deterministic dry-run operations for one candidate."""
    operations: list[dict[str, Any]] = []
    new_paths = set(candidate.files)
    removals = (set(candidate.old_owned) | set(candidate.adopted_legacy)) - new_paths
    for relative in sorted(removals):
        path = candidate.target / relative
        old = path.read_bytes() if path.is_file() else b""
        operations.append(
            {
                "target": candidate.host,
                "skill": candidate.skill,
                "operation": "remove",
                "path": relative,
                "old_digest": _file_digest(old),
                "new_digest": None,
                "diff": None,
            }
        )
    for relative in sorted(candidate.files):
        rendered = candidate.files[relative]
        path = candidate.target / relative
        old = path.read_bytes() if path.is_file() else b""
        if (
            path.is_file()
            and old == rendered.content
            and stat.S_IMODE(path.stat().st_mode) == rendered.mode
        ):
            continue
        operations.append(
            {
                "target": candidate.host,
                "skill": candidate.skill,
                "operation": "change" if path.exists() else "add",
                "path": relative,
                "old_digest": _file_digest(old) if path.exists() else None,
                "new_digest": _file_digest(rendered.content),
                "diff": _unified_diff(old, rendered.content, relative),
            }
        )
    manifest_path = candidate.target / MANIFEST_NAME
    old_manifest = manifest_path.read_bytes() if manifest_path.is_file() else b""
    if old_manifest != candidate.manifest:
        operations.append(
            {
                "target": candidate.host,
                "skill": candidate.skill,
                "operation": "change" if manifest_path.exists() else "add",
                "path": MANIFEST_NAME,
                "old_digest": _file_digest(old_manifest) if manifest_path.exists() else None,
                "new_digest": _file_digest(candidate.manifest),
                "diff": _unified_diff(old_manifest, candidate.manifest, MANIFEST_NAME),
            }
        )
    return operations


def _affected_paths(candidate: Candidate) -> set[Path]:
    relative_paths = set(candidate.files) | set(candidate.old_owned) | set(candidate.adopted_legacy)
    paths = {candidate.target / relative for relative in relative_paths}
    paths.add(candidate.target / MANIFEST_NAME)
    return paths


def _parent_directories(candidate: Candidate) -> set[Path]:
    directories = {candidate.target}
    for path in _affected_paths(candidate):
        current = path.parent
        while current != candidate.target.parent:
            directories.add(current)
            if current == candidate.target:
                break
            current = current.parent
    current = candidate.target
    while True:
        directories.add(current)
        if current.exists() or current.parent == current:
            break
        current = current.parent
    return directories


def _snapshot(candidate: Candidate) -> TargetSnapshot:
    files: dict[Path, FileState] = {}
    for path in _affected_paths(candidate):
        _assert_no_symlink_components(path)
        if path.exists():
            if not path.is_file():
                raise InstallError(f"affected path is not a regular file: {path}")
            files[path] = FileState(
                exists=True,
                content=path.read_bytes(),
                mode=stat.S_IMODE(path.stat().st_mode),
            )
        else:
            files[path] = FileState(exists=False)
    directories = {path: path.is_dir() for path in _parent_directories(candidate)}
    return TargetSnapshot(files=files, directories=directories)


def _atomic_write(path: Path, content: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _restore_snapshot(snapshot: TargetSnapshot) -> None:
    for path, state in sorted(snapshot.files.items(), key=lambda item: len(item[0].parts)):
        if state.exists:
            if path.exists() and path.is_dir():
                raise InstallError(f"cannot restore file over directory: {path}")
            _atomic_write(path, state.content, state.mode)
        elif path.exists():
            if path.is_file() or path.is_symlink():
                path.unlink()
            else:
                raise InstallError(f"cannot remove unexpected directory during rollback: {path}")
    for path, existed in sorted(
        snapshot.directories.items(), key=lambda item: len(item[0].parts), reverse=True
    ):
        if not existed and path.is_dir():
            with contextlib.suppress(OSError):
                path.rmdir()


def _persist_backup(
    candidate: Candidate, snapshot: TargetSnapshot, backup_root: Path, transaction_id: str
) -> Path | None:
    existing = {path: state for path, state in snapshot.files.items() if state.exists}
    if not existing:
        return None
    backup = backup_root / transaction_id / candidate.host / candidate.skill
    for path, state in existing.items():
        try:
            relative = path.relative_to(candidate.target)
        except ValueError as error:
            raise InstallError(f"backup path escapes target: {path}") from error
        destination = backup / relative
        _atomic_write(destination, state.content, state.mode)
    recovery = {
        "schema_version": SCHEMA_VERSION,
        "target": str(candidate.target),
        "host": candidate.host,
        "skill": candidate.skill,
        "files": [str(path.relative_to(candidate.target)) for path in sorted(existing)],
    }
    _atomic_write(
        backup / "recovery.json",
        json.dumps(recovery, indent=2, sort_keys=True).encode("utf-8") + b"\n",
        0o644,
    )
    return backup


def install_candidates(
    candidates: Sequence[Candidate],
    *,
    backup_root: Path,
    fail_after_operations: int | None = None,
) -> list[Path]:
    """Commit all candidates as one transaction, rolling every target back on failure."""
    snapshots = {candidate.target: _snapshot(candidate) for candidate in candidates}
    transaction_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid()}"
    backups: list[Path] = []
    for candidate in candidates:
        backup = _persist_backup(
            candidate, snapshots[candidate.target], backup_root, transaction_id
        )
        if backup is not None:
            backups.append(backup)

    operation_count = 0

    def tick() -> None:
        nonlocal operation_count
        operation_count += 1
        if fail_after_operations is not None and operation_count == fail_after_operations:
            raise InstallError("injected transaction failure")

    try:
        for candidate in candidates:
            candidate.target.mkdir(parents=True, exist_ok=True)
            removals = (set(candidate.old_owned) | set(candidate.adopted_legacy)) - set(
                candidate.files
            )
            for relative in sorted(removals, reverse=True):
                path = candidate.target / relative
                if path.exists():
                    path.unlink()
                    tick()
            for relative in sorted(candidate.files):
                rendered = candidate.files[relative]
                _atomic_write(candidate.target / relative, rendered.content, rendered.mode)
                tick()
            _atomic_write(candidate.target / MANIFEST_NAME, candidate.manifest, 0o644)
            tick()
            for directory in sorted(
                {candidate.target / PurePosixPath(path).parent for path in removals},
                key=lambda value: len(value.parts),
                reverse=True,
            ):
                if directory != candidate.target and directory.is_dir():
                    with contextlib.suppress(OSError):
                        directory.rmdir()
    except Exception as error:
        rollback_errors: list[str] = []
        for candidate in reversed(candidates):
            try:
                _restore_snapshot(snapshots[candidate.target])
            except Exception as rollback_error:
                rollback_errors.append(f"{candidate.host}/{candidate.skill}: {rollback_error}")
        detail = f"; rollback errors: {', '.join(rollback_errors)}" if rollback_errors else ""
        raise InstallError(f"transaction failed and was rolled back: {error}{detail}") from error
    return backups


def restore_backup(backup: Path, *, home: Path, codex_home: Path | None = None) -> Path:
    """Restore a pre-install snapshot while preserving unrelated user files."""
    backup = backup.resolve()
    recovery_path = backup / "recovery.json"
    if recovery_path.is_symlink() or not recovery_path.is_file():
        raise InstallError(f"missing safe recovery metadata: {recovery_path}")
    try:
        recovery = json.loads(recovery_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InstallError(f"cannot parse recovery metadata: {error}") from error
    if not isinstance(recovery, dict) or recovery.get("schema_version") not in {1, SCHEMA_VERSION}:
        raise InstallError("unsupported recovery schema")
    host_value = recovery.get("host")
    if not isinstance(host_value, str) or host_value not in HOSTS:
        raise InstallError("invalid recovery host")
    host: Host = host_value
    skill_value = recovery.get("skill", "gen-plan")
    if not isinstance(skill_value, str) or skill_value not in SKILLS:
        raise InstallError("invalid recovery skill")
    skill: Skill = skill_value
    target = target_for(host, home, codex_home, skill).resolve()
    if recovery.get("target") != str(target):
        raise InstallError("recovery target does not match the selected home")
    files_value = recovery.get("files")
    if not isinstance(files_value, list) or not all(isinstance(item, str) for item in files_value):
        raise InstallError("invalid recovery file list")
    backup_files = frozenset(_safe_relative(cast(str, item)) for item in files_value)
    for relative in backup_files:
        source = backup / relative
        _assert_no_symlink_components(source)
        if not source.is_file():
            raise InstallError(f"missing recovery file: {source}")

    current_owned, current_manifest = _load_manifest(target, host, skill)
    if current_manifest is None:
        raise InstallError(f"target is not a managed installation: {target}")
    for relative in backup_files - current_owned - {MANIFEST_NAME}:
        destination = target / relative
        if destination.exists():
            raise InstallError(f"restore would overwrite an unowned file: {destination}")

    rollback_candidate = Candidate(
        host=host,
        skill=skill,
        target=target,
        files={},
        manifest=b"",
        old_owned=current_owned,
        adopted_legacy=backup_files,
        source_digest="",
    )
    snapshot = _snapshot(rollback_candidate)
    try:
        for relative in sorted(current_owned | {MANIFEST_NAME}, reverse=True):
            path = target / relative
            if path.exists():
                path.unlink()
        for relative in sorted(backup_files):
            source = backup / relative
            _atomic_write(
                target / relative,
                source.read_bytes(),
                stat.S_IMODE(source.stat().st_mode),
            )
        for directory in sorted(
            {target / PurePosixPath(relative).parent for relative in current_owned},
            key=lambda value: len(value.parts),
            reverse=True,
        ):
            if directory != target and directory.is_dir():
                with contextlib.suppress(OSError):
                    directory.rmdir()
    except Exception as error:
        try:
            _restore_snapshot(snapshot)
        except Exception as rollback_error:
            raise InstallError(
                f"restore failed and rollback also failed: {error}; {rollback_error}"
            ) from error
        raise InstallError(f"restore failed and was rolled back: {error}") from error
    return target


def _hosts_from_target(value: str) -> tuple[Host, ...]:
    if value == "all":
        return HOSTS
    return (cast(Host, value),)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=(*HOSTS, "all"), default="all")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--adopt-existing", action="store_true")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--codex-home", type=Path)
    parser.add_argument("--backup-root", type=Path)
    parser.add_argument("--restore-backup", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the installer."""
    args = build_parser().parse_args(argv)
    home = cast(Path, args.home).resolve()
    codex_home = cast(Path | None, args.codex_home)
    if codex_home is not None:
        codex_home = codex_home.resolve()
    source_root = _canonical_source_root()
    try:
        restore_path = cast(Path | None, args.restore_backup)
        if restore_path is not None:
            restored_target = restore_backup(restore_path, home=home, codex_home=codex_home)
            print(f"RESTORED: {restored_target}")
            return 0
        candidates = [
            stage_candidate(
                source_root=source_root,
                host=host,
                skill=skill,
                target=target_for(host, home, codex_home, skill),
                adopt_existing=cast(bool, args.adopt_existing),
            )
            for host in _hosts_from_target(cast(str, args.target))
            for skill in SKILLS
        ]
        operations = [
            operation for candidate in candidates for operation in candidate_operations(candidate)
        ]
        summary: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "dry_run": cast(bool, args.dry_run),
            "transaction": "planned" if args.dry_run else "committed",
            "operations": operations,
            "source_digest": candidates[0].source_digest if candidates else None,
        }
        if not args.dry_run:
            backup_root = cast(Path | None, args.backup_root)
            if backup_root is None:
                backup_root = home / ".local" / "state" / "gen-plan" / "backups"
            backups = install_candidates(candidates, backup_root=backup_root)
            summary["backups"] = [str(path) for path in backups]
    except (InstallError, OSError) as error:
        print(
            json.dumps({"schema_version": SCHEMA_VERSION, "status": "failed", "error": str(error)})
        )
        return 2

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        mode = "DRY-RUN" if args.dry_run else "INSTALLED"
        print(f"{mode}: {len(operations)} operation(s)")
        for operation in operations:
            print(
                f"{operation['target']}/{operation['skill']}: "
                f"{operation['operation']} {operation['path']}"
            )
            if args.dry_run and operation["diff"]:
                print(operation["diff"], end="" if operation["diff"].endswith("\n") else "\n")
        if not args.dry_run:
            for backup in summary.get("backups", []):
                print(f"backup: {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
