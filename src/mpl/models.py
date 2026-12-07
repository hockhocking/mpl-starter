"""Data models and YAML serialization for the Master Prompt Library."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any
import yaml


PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
ESCAPED_OPEN_TOKEN = "\ue000"


class _LiteralStr(str):
    """Marker string serialized as a literal YAML block scalar (`|`)."""


def _literal_representer(dumper: yaml.SafeDumper, data: _LiteralStr) -> yaml.ScalarNode:
    return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style="|")


class LibraryYamlDumper(yaml.SafeDumper):
    """Custom SafeDumper that emits multiline strings using literal block style."""


LibraryYamlDumper.add_representer(_LiteralStr, _literal_representer)


def _wrap_multiline(value: str) -> str:
    return _LiteralStr(value) if isinstance(value, str) and "\n" in value else value


def extract_template_placeholders(template: str) -> list[str]:
    """Return unique unescaped `{{variable}}` names in order of appearance."""
    masked = template.replace(r"\{{", ESCAPED_OPEN_TOKEN)
    seen: set[str] = set()
    ordered: list[str] = []
    for match in PLACEHOLDER_RE.finditer(masked):
        name = match.group(1)
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def bump_patch_version(version: str) -> str:
    """Increment the patch component of a semver string (`1.0.0` -> `1.0.1`)."""
    parts = version.strip().split(".")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    return "1.0.1"


@dataclass
class VariableSpec:
    name: str
    required: bool = True
    default: str | None = None
    description: str = ""
    example: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "required": bool(self.required),
            "default": self.default,
            "description": self.description,
            "example": self.example,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VariableSpec:
        raw_default = data.get("default")
        return cls(
            name=str(data["name"]),
            required=bool(data.get("required", True)),
            default=str(raw_default) if raw_default not in (None, "") else None,
            description=str(data.get("description") or ""),
            example=str(data.get("example") or ""),
        )


@dataclass
class ChangelogEntry:
    version: str
    date: str
    notes: str

    def to_dict(self) -> dict[str, str]:
        return {
            "version": self.version,
            "date": self.date,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChangelogEntry:
        return cls(
            version=str(data.get("version", "1.0.0")),
            date=str(data.get("date", "")),
            notes=str(data.get("notes", "")),
        )


@dataclass
class TestCaseSpec:
    __test__ = False

    name: str
    rubric: list[str] = field(default_factory=list)
    inputs: dict[str, str] = field(default_factory=dict)
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name}
        if self.description:
            out["description"] = self.description
        if self.inputs:
            out["inputs"] = dict(self.inputs)
        out["rubric"] = list(self.rubric)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TestCaseSpec:
        raw_inputs = data.get("inputs") or {}
        return cls(
            name=str(data.get("name", "default")),
            rubric=[str(x) for x in (data.get("rubric") or [])],
            inputs={str(k): str(v) for k, v in raw_inputs.items()},
            description=str(data.get("description") or ""),
        )


@dataclass
class PromptDefinition:
    id: str
    title: str
    category: str
    subcategory: str
    tags: list[str]
    description: str
    template: str
    output_format: str = ""
    version: str = "1.0.0"
    status: str = "stable"
    quality: int = 100
    last_updated: str = ""
    source_file: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    variables: list[VariableSpec] = field(default_factory=list)
    changelog: list[ChangelogEntry] = field(default_factory=list)
    tests: list[TestCaseSpec] = field(default_factory=list)

    @property
    def variables_summary(self) -> str:
        """Format variables summary matching the Sheet `Variables` column (`var*, opt_var`)."""
        tokens = [f"{v.name}*" if v.required else v.name for v in self.variables]
        return ", ".join(tokens)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "subcategory": self.subcategory,
            "tags": list(self.tags),
            "description": self.description,
            "version": self.version,
            "status": self.status,
            "quality": int(self.quality),
            "last_updated": self.last_updated,
            "output_format": self.output_format,
        }
        if self.metadata:
            out["metadata"] = dict(self.metadata)
        out["variables"] = [v.to_dict() for v in self.variables]
        out["template"] = _wrap_multiline(self.template)
        out["changelog"] = [c.to_dict() for c in self.changelog]
        out["tests"] = [t.to_dict() for t in self.tests]
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any], source_file: str = "") -> PromptDefinition:
        return cls(
            id=str(data["id"]),
            title=str(data.get("title", "")),
            category=str(data.get("category", "")),
            subcategory=str(data.get("subcategory", "")),
            tags=[str(t) for t in (data.get("tags") or [])],
            description=str(data.get("description", "")),
            template=str(data.get("template", "")),
            output_format=str(data.get("output_format", "")),
            version=str(data.get("version", "1.0.0")),
            status=str(data.get("status", "stable")),
            quality=int(data.get("quality", data.get("quality_score", 100))),
            last_updated=str(data.get("last_updated", "")),
            source_file=source_file,
            metadata=dict(data.get("metadata") or {}),
            variables=[VariableSpec.from_dict(v) for v in (data.get("variables") or [])],
            changelog=[ChangelogEntry.from_dict(c) for c in (data.get("changelog") or [])],
            tests=[TestCaseSpec.from_dict(t) for t in (data.get("tests") or [])],
        )


def default_repo_root() -> Path:
    """Resolve repository root relative to `src/mpl/models.py` or current working directory."""
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "library" / "prompts").is_dir():
        return candidate
    return Path.cwd()


def load_library(prompts_dir: Path | None = None) -> list[PromptDefinition]:
    """Load all YAML prompt definitions from `library/prompts/*.yaml`."""
    target_dir = prompts_dir or (default_repo_root() / "library" / "prompts")
    loader_cls = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    prompts: list[PromptDefinition] = []
    for yaml_path in sorted(target_dir.glob("*.yaml")):
        raw = yaml.load(yaml_path.read_text(encoding="utf-8"), Loader=loader_cls) or {}
        for item in raw.get("prompts", []):
            prompts.append(PromptDefinition.from_dict(item, source_file=yaml_path.name))
    return prompts


def save_yaml_file(yaml_path: Path, prompts: list[PromptDefinition]) -> None:
    """Write a list of `PromptDefinition` items to a canonical YAML file."""
    header = (
        f"# Master Prompt Library — Canonical Prompt Definitions ({yaml_path.name})\n"
        f"# Prompts in file: {len(prompts)} | Source of Truth for Google Sheets & mpl CLI\n\n"
    )
    body = yaml.dump(
        {"prompts": [p.to_dict() for p in prompts]},
        Dumper=LibraryYamlDumper,
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )
    yaml_path.write_text(header + body, encoding="utf-8")
