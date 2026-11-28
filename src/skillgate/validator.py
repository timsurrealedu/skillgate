"""YAML frontmatter validator and linter for agent skills.

Detects duplicate keys, malformed YAML, missing name/description,
and name-folder mismatches that cause Antigravity, Go yaml.v3,
and other strict parsers to reject customizations.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re
from typing import Any

import yaml

from .config import GatewayConfig


@dataclass(frozen=True)
class SkillValidationError:
    file: str
    kind: str  # "duplicate_key" | "yaml_syntax" | "missing_field" | "name_mismatch" | "no_frontmatter"
    message: str
    line: int | None = None
    column: int | None = None
    key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML loader that records duplicate keys in mappings with their line numbers."""

    def __init__(self, stream: Any):
        super().__init__(stream)
        self.duplicates: list[tuple[str, int, int]] = []


def _unique_construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            line = key_node.start_mark.line + 1
            col = key_node.start_mark.column + 1
            loader.duplicates.append((str(key), line, col))
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _unique_construct_mapping,
)


def extract_frontmatter(text: str) -> tuple[str | None, str]:
    """Extract (frontmatter_yaml, markdown_body) from SKILL.md text."""
    match = re.match(r"^\s*---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.DOTALL)
    if not match:
        return None, text
    return match.group(1), match.group(2)


def validate_skill_text(
    text: str, expected_name: str | None = None, filename: str = "SKILL.md"
) -> tuple[list[SkillValidationError], dict[str, Any] | None]:
    """Validate skill text and return (errors, parsed_frontmatter)."""
    errors: list[SkillValidationError] = []
    fm_raw, _ = extract_frontmatter(text)

    if fm_raw is None:
        errors.append(
            SkillValidationError(
                file=filename,
                kind="no_frontmatter",
                message="File missing frontmatter delimiter ('---').",
            )
        )
        return errors, None

    loader = _UniqueKeyLoader(fm_raw)
    try:
        data = loader.get_single_data()
    except yaml.YAMLError as exc:
        line = getattr(exc.problem_mark, "line", 0) + 1 if hasattr(exc, "problem_mark") else None
        col = getattr(exc.problem_mark, "column", 0) + 1 if hasattr(exc, "problem_mark") else None
        errors.append(
            SkillValidationError(
                file=filename,
                kind="yaml_syntax",
                message=f"YAML syntax error: {exc}",
                line=line,
                column=col,
            )
        )
        return errors, None

    # Report duplicate keys
    for dup_key, line, col in loader.duplicates:
        errors.append(
            SkillValidationError(
                file=filename,
                kind="duplicate_key",
                message=f"Duplicate mapping key {dup_key!r} defined at frontmatter line {line}.",
                line=line,
                column=col,
                key=dup_key,
            )
        )

    if not isinstance(data, dict):
        errors.append(
            SkillValidationError(
                file=filename,
                kind="yaml_syntax",
                message="Frontmatter must be a YAML mapping (dictionary).",
            )
        )
        return errors, None

    # Required fields
    name = data.get("name")
    if not name or not str(name).strip():
        errors.append(
            SkillValidationError(
                file=filename,
                kind="missing_field",
                message="Missing required frontmatter field 'name'.",
                key="name",
            )
        )
    elif expected_name and str(name).strip() != expected_name:
        errors.append(
            SkillValidationError(
                file=filename,
                kind="name_mismatch",
                message=f"Frontmatter name {name!r} does not match directory name {expected_name!r}.",
                key="name",
            )
        )

    desc = data.get("description")
    if not desc or not str(desc).strip():
        errors.append(
            SkillValidationError(
                file=filename,
                kind="missing_field",
                message="Missing required frontmatter field 'description'.",
                key="description",
            )
        )

    return errors, data


def validate_skill_file(path: Path) -> tuple[list[SkillValidationError], dict[str, Any] | None]:
    """Validate a single SKILL.md file on disk."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return [
            SkillValidationError(
                file=str(path),
                kind="io_error",
                message=f"Failed reading file: {exc}",
            )
        ], None
    expected_name = path.parent.name if path.name.lower() == "skill.md" else None
    return validate_skill_text(text, expected_name=expected_name, filename=str(path))


def fix_skill_frontmatter(path: Path) -> tuple[bool, list[str]]:
    """Fix duplicate keys in a SKILL.md file by removing earlier duplicate definitions.
    
    Returns (was_modified, list_of_fixed_keys).
    """
    text = path.read_text(encoding="utf-8", errors="ignore")
    fm_raw, body = extract_frontmatter(text)
    if fm_raw is None:
        return False, []

    loader = _UniqueKeyLoader(fm_raw)
    try:
        data = loader.get_single_data()
    except Exception:
        return False, []

    if not loader.duplicates or not isinstance(data, dict):
        return False, []

    # Map each duplicate key to line numbers to remove
    # loader.duplicates has (key, line, col) for later occurrences.
    # Go through lines and keep only the latest definition for simple scalar duplicate keys.
    fixed_keys: set[str] = set()
    fm_lines = fm_raw.splitlines()

    # Process each duplicate key
    for dup_key, _dup_line, _ in loader.duplicates:
        fixed_keys.add(dup_key)
        # Find all lines matching `^(\s*)<dup_key>:\s*`
        pat = re.compile(rf"^(\s*){re.escape(dup_key)}:\s*(.*)$")
        matching_indices = [idx for idx, line in enumerate(fm_lines) if pat.match(line)]
        if len(matching_indices) > 1:
            # Remove all but the last occurrence
            for idx in matching_indices[:-1]:
                fm_lines[idx] = None  # mark for deletion

    new_fm_lines = [line for line in fm_lines if line is not None]
    new_text = f"---\n{chr(10).join(new_fm_lines)}\n---\n{body}"
    path.write_text(new_text, encoding="utf-8")
    return True, sorted(fixed_keys)


def lint_skills(cfg: GatewayConfig, fix: bool = False) -> dict[str, Any]:
    """Scan all skills in cfg.skill_dirs and return a linting report."""
    total_scanned = 0
    valid_count = 0
    issues: list[dict[str, Any]] = []
    fixed: list[dict[str, Any]] = []

    for spec in cfg.skill_dirs:
        if not spec.path.is_dir():
            continue
        for skill_dir in sorted(spec.path.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                continue
            total_scanned += 1

            if fix:
                modified, fixed_keys = fix_skill_frontmatter(skill_md)
                if modified:
                    fixed.append({"file": str(skill_md), "fixed_keys": fixed_keys})

            errs, _ = validate_skill_file(skill_md)
            if errs:
                for err in errs:
                    issues.append(err.to_dict())
            else:
                valid_count += 1

    return {
        "total_scanned": total_scanned,
        "valid": valid_count,
        "invalid": total_scanned - valid_count,
        "fixed_count": len(fixed),
        "fixed": fixed,
        "issues": issues,
    }
