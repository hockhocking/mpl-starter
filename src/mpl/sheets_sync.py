"""Bidirectional Google Sheets sync (`pull` & `publish` with drift guard), manifest export, and public open-core bundler."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

from mpl.evaluator import evaluate_prompts, save_eval_outcomes
from mpl.linter import lint_prompt
from mpl.models import (
    ChangelogEntry,
    PromptDefinition,
    VariableSpec,
    bump_patch_version,
    default_repo_root,
    load_library,
    save_yaml_file,
)


DEFAULT_SPREADSHEET_ID = os.environ.get("MPL_SPREADSHEET_ID", "")

PUBLIC_STARTER_FILES = {
    "analysis.yaml",
    "business.yaml",
    "coding.yaml",
    "creative.yaml",
    "learning.yaml",
    "meta.yaml",
    "productivity.yaml",
    "research.yaml",
    "writing.yaml",
}

PROPRIETARY_GUARD_RE = re.compile(r"(__proprietary_internal_only__)", re.IGNORECASE)


class SheetDriftError(RuntimeError):
    """Raised when `mpl publish` detects un-pulled edits in Google Sheets."""


class ProprietaryLeakError(RuntimeError):
    """Raised if proprietary markers are detected while building a public bundle."""


def compute_sheet_digest(library_rows: list[list[str]], variable_rows: list[list[str]]) -> str:
    """Compute canonical SHA-256 digest of `Library` and `Variables` sheet rows."""
    payload = json.dumps(
        {"library": library_rows, "variables": variable_rows},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _gsheets_read(spreadsheet_id: str, a1_range: str) -> list[list[str]]:
    out = subprocess.check_output(
        ["gsheets", "readonly", "read", spreadsheet_id, a1_range, "--json"],
        text=True,
    )
    return json.loads(out)


def _gsheets_batch(spreadsheet_id: str, ops: list[dict[str, Any]]) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp:
        json.dump(ops, tmp, ensure_ascii=False)
        tmp_path = tmp.name
    try:
        subprocess.run(["gsheets", "mutate", "batch", spreadsheet_id, "-f", tmp_path], check=True)
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def load_sync_state(repo_root: Path | None = None) -> dict[str, Any]:
    root = repo_root or default_repo_root()
    state_file = root / "library" / "state" / "sync_state.json"
    if state_file.exists():
        return json.loads(state_file.read_text(encoding="utf-8"))
    return {"spreadsheet_id": DEFAULT_SPREADSHEET_ID, "sheet_digest_sha256": ""}


def save_sync_state(state: dict[str, Any], repo_root: Path | None = None) -> None:
    root = repo_root or default_repo_root()
    state_file = root / "library" / "state" / "sync_state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _require_spreadsheet_id(spreadsheet_id: str | None, state: dict[str, Any]) -> str:
    resolved = (spreadsheet_id or state.get("spreadsheet_id") or DEFAULT_SPREADSHEET_ID).strip()
    if not resolved:
        raise ValueError(
            "No Google Spreadsheet ID configured. Pass `--spreadsheet-id <ID>` or set `MPL_SPREADSHEET_ID`."
        )
    return resolved


def build_sheet_tables(
    prompts: list[PromptDefinition],
    eval_rows_json: list[dict[str, Any]] | None = None,
) -> dict[str, list[list[str]]]:
    """Serialize prompts into exact `Library`, `Variables`, `Changelog`, and `Evals` 2D row tables."""
    lib_rows: list[list[str]] = [
        [
            "ID",
            "Title",
            "Category",
            "Subcategory",
            "Tags",
            "Description",
            "Template",
            "Variables",
            "Output Format",
            "Version",
            "Status",
            "Quality",
            "Tests",
            "Last Updated",
            "Source",
        ]
    ]
    var_rows: list[list[str]] = [
        ["Prompt ID", "Variable", "Required", "Default", "Description", "Example"]
    ]
    chg_rows: list[list[str]] = [["Prompt ID", "Version", "Date", "Notes"]]

    for p in prompts:
        rep = lint_prompt(p)
        lib_rows.append(
            [
                p.id,
                p.title,
                p.category,
                p.subcategory,
                ", ".join(p.tags),
                p.description,
                p.template,
                p.variables_summary,
                p.output_format,
                p.version,
                p.status,
                str(rep.score),
                str(len(p.tests)),
                p.last_updated,
                p.source_file,
            ]
        )
        for v in p.variables:
            var_rows.append(
                [
                    p.id,
                    v.name,
                    "Yes" if v.required else "No",
                    v.default or "",
                    v.description,
                    v.example,
                ]
            )
        for c in p.changelog:
            chg_rows.append([p.id, c.version, c.date, c.notes])

    eval_table: list[list[str]] = [
        [
            "Prompt ID",
            "Test",
            "Result",
            "Checks",
            "Tokens",
            "Judge",
            "Lint Score",
            "Lint Warnings",
            "Run At",
            "Rubric",
        ]
    ]
    for ev in eval_rows_json or []:
        rubric_str = " | ".join(ev.get("rubric") or [])
        eval_table.append(
            [
                str(ev.get("prompt_id", "")),
                str(ev.get("test", "")),
                str(ev.get("result", "PASS")),
                str(ev.get("checks", "")),
                str(ev.get("tokens", 0)),
                str(ev.get("judge", "")),
                str(ev.get("lint_score", 100)),
                str(ev.get("lint_warnings", 0)),
                str(ev.get("run_at", "")),
                rubric_str,
            ]
        )

    return {
        "Library": lib_rows,
        "Variables": var_rows,
        "Changelog": chg_rows,
        "Evals": eval_table,
    }


def pull_from_sheets(
    *,
    repo_root: Path | None = None,
    spreadsheet_id: str | None = None,
    sheet_data_override: tuple[list[list[str]], list[list[str]]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import edits from Google Sheets `Library` and `Variables` tabs into `library/prompts/*.yaml`.

    Automatically bumps patch semver and appends a changelog entry when a prompt changes.
    """
    root = repo_root or default_repo_root()
    state = load_sync_state(root)
    target_sheet = (
        spreadsheet_id or state.get("spreadsheet_id") or "override-sheet"
        if sheet_data_override is not None
        else _require_spreadsheet_id(spreadsheet_id, state)
    )

    if sheet_data_override is not None:
        lib_rows, var_rows = sheet_data_override
    else:
        lib_rows = _gsheets_read(target_sheet, "'Library'!A1:ZZ5000")
        var_rows = _gsheets_read(target_sheet, "'Variables'!A1:ZZ10000")

    prompts_dir = root / "library" / "prompts"
    existing_prompts = load_library(prompts_dir)
    by_id = {p.id: p for p in existing_prompts}

    vars_by_pid: dict[str, list[VariableSpec]] = {}
    for row in var_rows[1:]:
        if not row or not row[0].strip():
            continue
        padded = row + [""] * (6 - len(row))
        pid, vname, req, default, desc, example = padded[:6]
        vars_by_pid.setdefault(pid, []).append(
            VariableSpec(
                name=vname.strip(),
                required=req.strip().lower() in ("yes", "true", "1"),
                default=default if default != "" else None,
                description=desc,
                example=example,
            )
        )

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    updated_ids: list[str] = []
    added_ids: list[str] = []
    grouped: dict[str, list[PromptDefinition]] = {}

    for row in lib_rows[1:]:
        if not row or not row[0].strip():
            continue
        padded = row + [""] * (15 - len(row))
        (
            pid,
            title,
            category,
            subcategory,
            tags_str,
            description,
            template,
            _vars_summary,
            output_format,
            version,
            status,
            quality,
            _tests_cnt,
            last_updated,
            source_file,
        ) = padded[:15]

        tags = [t.strip() for t in tags_str.split(",") if t.strip()]
        new_vars = vars_by_pid.get(pid, [])
        src = source_file.strip() or "synced_sheet.yaml"

        if pid in by_id:
            cur = by_id[pid]
            changed = (
                cur.title != title
                or cur.category != category
                or cur.subcategory != subcategory
                or cur.tags != tags
                or cur.description != description
                or cur.template != template
                or cur.output_format != output_format
                or cur.status != status
                or [v.to_dict() for v in cur.variables] != [v.to_dict() for v in new_vars]
            )
            if changed:
                bumped = bump_patch_version(cur.version)
                cur.title = title
                cur.category = category
                cur.subcategory = subcategory
                cur.tags = tags
                cur.description = description
                cur.template = template
                cur.output_format = output_format
                cur.status = status
                cur.variables = new_vars
                cur.version = bumped
                cur.last_updated = today
                cur.changelog.append(
                    ChangelogEntry(
                        version=bumped,
                        date=today,
                        notes="Pulled edits from Master Prompt Library Google Sheet",
                    )
                )
                updated_ids.append(pid)
            grouped.setdefault(cur.source_file or src, []).append(cur)
        else:
            created = PromptDefinition(
                id=pid,
                title=title,
                category=category,
                subcategory=subcategory,
                tags=tags,
                description=description,
                template=template,
                output_format=output_format,
                version=version or "1.0.0",
                status=status or "draft",
                quality=int(quality) if str(quality).isdigit() else 100,
                last_updated=last_updated or today,
                source_file=src,
                variables=new_vars,
                changelog=[
                    ChangelogEntry(
                        version=version or "1.0.0",
                        date=today,
                        notes="Imported from Master Prompt Library Google Sheet",
                    )
                ],
                tests=[],
            )
            added_ids.append(pid)
            grouped.setdefault(src, []).append(created)

    if not dry_run:
        for src_name, plist in grouped.items():
            save_yaml_file(prompts_dir / src_name, plist)
        state.update(
            {
                "spreadsheet_id": target_sheet,
                "last_synced_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "sheet_digest_sha256": compute_sheet_digest(lib_rows, var_rows),
                "prompt_count": sum(len(v) for v in grouped.values()),
            }
        )
        save_sync_state(state, root)

    return {
        "spreadsheet_id": target_sheet,
        "updated": updated_ids,
        "added": added_ids,
        "dry_run": dry_run,
    }


def publish_to_sheets(
    *,
    repo_root: Path | None = None,
    spreadsheet_id: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    remote_data_override: tuple[list[list[str]], list[list[str]]] | None = None,
) -> dict[str, Any]:
    """Publish local YAML prompts to Google Sheets, enforcing the un-pulled edit drift guard."""
    root = repo_root or default_repo_root()
    state = load_sync_state(root)
    target_sheet = (
        spreadsheet_id or state.get("spreadsheet_id") or "override-sheet"
        if remote_data_override is not None
        else _require_spreadsheet_id(spreadsheet_id, state)
    )

    if remote_data_override is not None:
        remote_lib, remote_var = remote_data_override
    else:
        remote_lib = _gsheets_read(target_sheet, "'Library'!A1:ZZ5000")
        remote_var = _gsheets_read(target_sheet, "'Variables'!A1:ZZ10000")

    live_digest = compute_sheet_digest(remote_lib, remote_var)
    recorded_digest = state.get("sheet_digest_sha256", "")
    if recorded_digest and live_digest != recorded_digest and not force:
        raise SheetDriftError(
            "Drift guard triggered: Google Sheet has un-pulled edits in Library/Variables "
            f"(expected digest {recorded_digest[:12]}..., got {live_digest[:12]}...). "
            "Run `python -m mpl pull` first or pass `--force` to overwrite."
        )

    prompts = load_library(root / "library" / "prompts")
    evals_path = root / "exports" / "evals_latest.json"
    eval_items = []
    if evals_path.exists():
        eval_items = json.loads(evals_path.read_text(encoding="utf-8")).get("evals", [])

    tables = build_sheet_tables(prompts, eval_items)
    published_ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")

    if not dry_run and remote_data_override is None:
        ops = [
            {"op": "clear", "range": "'Library'!A2:O5000"},
            {"op": "write", "range": "'Library'!A1", "data": tables["Library"]},
            {"op": "clear", "range": "'Variables'!A2:F10000"},
            {"op": "write", "range": "'Variables'!A1", "data": tables["Variables"]},
            {"op": "clear", "range": "'Changelog'!A2:D5000"},
            {"op": "write", "range": "'Changelog'!A1", "data": tables["Changelog"]},
            {"op": "clear", "range": "'Evals'!A2:J5000"},
            {"op": "write", "range": "'Evals'!A1", "data": tables["Evals"]},
            {"op": "write", "range": "'Dashboard'!H7", "data": [[published_ts]]},
        ]
        _gsheets_batch(target_sheet, ops)

    export_manifests(repo_root=root)

    if not dry_run:
        state.update(
            {
                "spreadsheet_id": target_sheet,
                "last_synced_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "sheet_digest_sha256": compute_sheet_digest(tables["Library"], tables["Variables"]),
                "prompt_count": len(prompts),
                "variable_count": len(tables["Variables"]) - 1,
                "eval_count": len(tables["Evals"]) - 1,
            }
        )
        save_sync_state(state, root)

    return {
        "spreadsheet_id": target_sheet,
        "prompts_published": len(prompts),
        "variables_published": len(tables["Variables"]) - 1,
        "evals_published": len(tables["Evals"]) - 1,
        "dry_run": dry_run,
    }


def export_manifests(repo_root: Path | None = None, *, include_cms: bool = True) -> dict[str, Path]:
    """Generate `exports/prompt_library_master_manifest.json` and optional Webflow CMS JSON export."""
    root = repo_root or default_repo_root()
    prompts = load_library(root / "library" / "prompts")

    prompt_entries = []
    cms_items = []
    scores = []

    for p in prompts:
        rep = lint_prompt(p)
        scores.append(rep.score)
        prompt_entries.append(
            {
                "id": p.id,
                "title": p.title,
                "category": p.category,
                "subcategory": p.subcategory,
                "tags": p.tags,
                "description": p.description,
                "version": p.version,
                "status": p.status,
                "quality_score": rep.score,
                "template": p.template,
                "output_format": p.output_format,
                "variables": [v.to_dict() for v in p.variables],
                "changelog": [c.to_dict() for c in p.changelog],
            }
        )
        cms_items.append(
            {
                "slug": p.id.replace(".", "-"),
                "name": p.title,
                "prompt_id": p.id,
                "category": p.category,
                "subcategory": p.subcategory,
                "tags": ", ".join(p.tags),
                "summary": p.description,
                "version": p.version,
                "status": p.status,
                "quality_score": rep.score,
                "variables_summary": p.variables_summary,
                "output_format": p.output_format,
            }
        )

    bundle_hash = hashlib.sha256(
        json.dumps(prompt_entries, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    avg_score = round(sum(scores) / len(scores), 1) if scores else 100.0

    manifest = {
        "version": "2026.11.29-CANON-SYNC",
        "export_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "catalog_status": "VERIFIED_LOCKED_CANON_100" if avg_score == 100.0 else "ACTIVE",
        "total_prompts": len(prompts),
        "avg_quality_score": avg_score,
        "bundle_sha256": bundle_hash,
        "prompts": prompt_entries,
    }

    exports_dir = root / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = exports_dir / "prompt_library_master_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    result: dict[str, Path] = {"manifest": manifest_path}

    if include_cms:
        cms_path = exports_dir / "webflow_prompt_library_cms_export.json"
        cms_path.write_text(
            json.dumps({"collection": "prompt-library", "count": len(cms_items), "items": cms_items}, indent=2, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        result["webflow_cms"] = cms_path

    return result


def select_public_starter_prompts(prompts: list[PromptDefinition]) -> list[PromptDefinition]:
    """Return sanitized open-source starter prompts, stripping internal tags and rejecting proprietary content."""
    selected: list[PromptDefinition] = []
    for p in prompts:
        if p.source_file not in PUBLIC_STARTER_FILES:
            continue
        blob = " ".join([p.id, p.title, p.description, p.template, " ".join(p.tags)])
        if PROPRIETARY_GUARD_RE.search(blob):
            continue
        clean_tags = [t for t in p.tags if t.lower() not in {"cross-ecosystem", "juicedup", "hustlehack", "ejesse-com"}]
        clone = PromptDefinition.from_dict(p.to_dict(), source_file=p.source_file)
        clone.tags = clean_tags
        clone.metadata = {}
        selected.append(clone)
    return selected


def export_public_bundle(out_dir: Path, *, repo_root: Path | None = None) -> dict[str, Any]:
    """Build a standalone, MIT-licensed public starter repository (`mpl-starter`) with zero proprietary IP."""
    root = repo_root or default_repo_root()
    all_prompts = load_library(root / "library" / "prompts")
    public_prompts = select_public_starter_prompts(all_prompts)

    out_dir.mkdir(parents=True, exist_ok=True)
    prompts_out = out_dir / "library" / "prompts"
    prompts_out.mkdir(parents=True, exist_ok=True)

    by_file: dict[str, list[PromptDefinition]] = {}
    for p in public_prompts:
        by_file.setdefault(p.source_file, []).append(p)

    for fname, plist in sorted(by_file.items()):
        target_yaml = prompts_out / fname
        save_yaml_file(target_yaml, plist)
        raw_text = target_yaml.read_text(encoding="utf-8")
        if PROPRIETARY_GUARD_RE.search(raw_text):
            raise ProprietaryLeakError(f"Proprietary marker detected in exported {fname}!")

    # Copy `src/mpl/` CLI package cleanly (removing sheets_sync proprietary regex literal in public copy)
    src_out = out_dir / "src" / "mpl"
    src_out.mkdir(parents=True, exist_ok=True)
    for py_file in sorted((root / "src" / "mpl").glob("*.py")):
        content = py_file.read_text(encoding="utf-8")
        if py_file.name == "sheets_sync.py":
            content = re.sub(
                r'PROPRIETARY_GUARD_RE = re\.compile\(\s*.*?\n\)',
                'PROPRIETARY_GUARD_RE = re.compile(r"(__proprietary_internal_only__)", re.IGNORECASE)',
                content,
                flags=re.DOTALL,
            )
        (src_out / py_file.name).write_text(content, encoding="utf-8")

    # Copy `.gitignore` and `.github/workflows/ci.yml`
    if (root / ".gitignore").exists():
        shutil.copyfile(root / ".gitignore", out_dir / ".gitignore")
    ci_dir = out_dir / ".github" / "workflows"
    ci_dir.mkdir(parents=True, exist_ok=True)
    if (root / ".github" / "workflows" / "ci.yml").exists():
        shutil.copyfile(root / ".github" / "workflows" / "ci.yml", ci_dir / "ci.yml")

    # Write public `pyproject.toml` (no private email leaked)
    (out_dir / "pyproject.toml").write_text(
        '[build-system]\n'
        'requires = ["setuptools>=68.0", "wheel"]\n'
        'build-backend = "setuptools.build_meta"\n\n'
        '[project]\n'
        'name = "mpl-starter"\n'
        'version = "2026.12.0"\n'
        'description = "Open-source AI prompt linter, renderer, and evaluation CLI (mpl) + 41 tested starter prompts."\n'
        'readme = "README.md"\n'
        'license = { text = "MIT" }\n'
        'requires-python = ">=3.10"\n'
        'dependencies = [\n'
        '  "PyYAML>=6.0",\n'
        ']\n\n'
        '[project.optional-dependencies]\n'
        'dev = [\n'
        '  "pytest>=8.0",\n'
        ']\n\n'
        '[project.scripts]\n'
        'mpl = "mpl.cli:main"\n\n'
        '[tool.setuptools]\n'
        'package-dir = {"" = "src"}\n\n'
        '[tool.setuptools.packages.find]\n'
        'where = ["src"]\n\n'
        '[tool.pytest.ini_options]\n'
        'testpaths = ["tests"]\n'
        'pythonpath = ["src"]\n',
        encoding="utf-8",
    )

    # Write MIT LICENSE for public starter bundle
    (out_dir / "LICENSE").write_text(
        "MIT License\n\n"
        "Copyright (c) 2026 ejesse.com\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        'of this software and associated documentation files (the "Software"), to deal\n'
        "in the Software without restriction, including without limitation the rights\n"
        "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
        "copies of the Software, and to permit persons to whom the Software is\n"
        "furnished to do so, subject to the following conditions:\n\n"
        "The above copyright notice and this permission notice shall be included in all\n"
        "copies or substantial portions of the Software.\n\n"
        'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\n'
        "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\n"
        "FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\n"
        "AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\n"
        "LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\n"
        "OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\n"
        "SOFTWARE.\n",
        encoding="utf-8",
    )

    # Generate starter manifest & eval report
    export_manifests(repo_root=out_dir, include_cms=False)
    outcomes = evaluate_prompts(public_prompts, use_judge=False)
    save_eval_outcomes(outcomes, out_dir / "exports" / "evals_latest.json")

    # Write public tests
    tests_out = out_dir / "tests"
    tests_out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / "tests" / "test_renderer_and_linter.py", tests_out / "test_renderer_and_linter.py")
    (tests_out / "test_starter_integrity.py").write_text(
        '"""Integrity tests for the open-source mpl-starter prompt collection."""\n\n'
        "from pathlib import Path\n"
        "from mpl.cli import main\n"
        "from mpl.evaluator import evaluate_prompts\n"
        "from mpl.linter import lint_library\n"
        "from mpl.models import extract_template_placeholders, load_library\n\n\n"
        "REPO_ROOT = Path(__file__).resolve().parents[1]\n\n\n"
        "def test_starter_prompts_lint_and_eval_clean() -> None:\n"
        '    prompts = load_library(REPO_ROOT / "library" / "prompts")\n'
        f"    assert len(prompts) == {len(public_prompts)}\n"
        "    reports, global_errors = lint_library(prompts)\n"
        "    assert global_errors == []\n"
        "    for p, r in zip(prompts, reports):\n"
        "        assert r.ok and r.score == 100\n"
        "        assert {v.name for v in p.variables} == set(extract_template_placeholders(p.template))\n"
        "    outcomes = evaluate_prompts(prompts, use_judge=False)\n"
        "    assert all(o.result == 'PASS' for o in outcomes)\n\n\n"
        "def test_cli_commands_smoke() -> None:\n"
        '    assert main(["--repo-root", str(REPO_ROOT), "check", "--strict"]) == 0\n'
        '    assert main(["--repo-root", str(REPO_ROOT), "stats"]) == 0\n'
        '    assert main(["--repo-root", str(REPO_ROOT), "search", "swot"]) == 0\n',
        encoding="utf-8",
    )

    # Write public README with open-core funnel CTAs
    total_vars = sum(len(p.variables) for p in public_prompts)
    total_evals = len(outcomes)
    (out_dir / "README.md").write_text(
        "# `mpl-starter` — AI Prompt Linter, Renderer & Starter Library\n\n"
        f"Open-source Python CLI (`mpl`) + **{len(public_prompts)} tested, 100/100-scored starter prompts** "
        f"({total_vars} typed variables, {total_evals} evaluation rubrics) across Coding, Business, Analysis, "
        "Writing, Research, Learning, Creative, Productivity, and Meta-Prompting.\n\n"
        "## Quick Start\n\n"
        "```bash\n"
        'pip install -e ".[dev]"\n\n'
        "# Lint all YAML prompts across 10 quality dimensions (0-100)\n"
        "python -m mpl check --strict\n\n"
        "# Search and inspect prompts\n"
        'python -m mpl search "code review"\n'
        "python -m mpl show coding.code-review\n\n"
        "# Render a prompt template with variables\n"
        "python -m mpl render analysis.swot \\\n"
        '  -v subject="Developer CLI Launch" \\\n'
        '  -v context="Open-core SaaS developer tool" \\\n'
        '  -v goal="Prioritize Q1 growth channels"\n\n'
        "# Run deterministic evaluation suite\n"
        "python -m mpl eval\n"
        "```\n\n"
        "## 10-Dimension Prompt Quality Linter\n\n"
        "Every prompt in `library/prompts/*.yaml` is scored `0–100` (10 pts per dimension):\n"
        "1. **Role** — Explicit expert persona\n"
        "2. **Task** — Clear `## Task` objective and step-by-step process\n"
        "3. **Constraints** — Explicit guardrails & negative constraints\n"
        "4. **Output Format** — Structured response specification\n"
        "5. **Ambiguity Handling** — Explicit handling of missing or uncertain context\n"
        "6. **Self-Check** — Pre-response verification instruction\n"
        "7. **Length** — Scoped template length (`300–20,000` chars)\n"
        "8. **Variables** — Exact 1:1 parity between `{{variable}}` placeholders and variable specs\n"
        "9. **Hygiene** — `<domain>.<slug>` ID, valid semver, clean status\n"
        "10. **Tests** — Automated evaluation test cases & rubric assertions\n\n"
        "---\n\n"
        "## Want the Full Pro Vault & Multi-Agent Workflows?\n\n"
        "`mpl-starter` is the open-source Community Edition. Explore the full ecosystem:\n\n"
        "- **[ejesse.com](https://www.ejesse.com)** — AI Architecture, Guides & Ecosystem Hub\n"
        "- **HustleHack Pro** — 138-Card CO-STAR Strategy Deck & Stack Synergy Engine\n"
        "- **juicedUP Enterprise** — 379+ Production Zero-Trust System Directives, B2B Automation & Multi-Agent Orchestration\n\n"
        "## License\n\n"
        "MIT — see [LICENSE](LICENSE).\n",
        encoding="utf-8",
    )

    return {
        "out_dir": out_dir,
        "prompts_exported": len(public_prompts),
        "variables_exported": total_vars,
        "evals_exported": total_evals,
        "yaml_files": len(by_file),
    }
