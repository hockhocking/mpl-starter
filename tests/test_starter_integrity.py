"""Integrity tests for the open-source mpl-starter prompt collection."""

from pathlib import Path
from mpl.cli import main
from mpl.evaluator import evaluate_prompts
from mpl.linter import lint_library
from mpl.models import extract_template_placeholders, load_library


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_starter_prompts_lint_and_eval_clean() -> None:
    prompts = load_library(REPO_ROOT / "library" / "prompts")
    assert len(prompts) == 41
    reports, global_errors = lint_library(prompts)
    assert global_errors == []
    for p, r in zip(prompts, reports):
        assert r.ok and r.score == 100
        assert {v.name for v in p.variables} == set(extract_template_placeholders(p.template))
    outcomes = evaluate_prompts(prompts, use_judge=False)
    assert all(o.result == 'PASS' for o in outcomes)


def test_cli_commands_smoke() -> None:
    assert main(["--repo-root", str(REPO_ROOT), "check", "--strict"]) == 0
    assert main(["--repo-root", str(REPO_ROOT), "stats"]) == 0
    assert main(["--repo-root", str(REPO_ROOT), "search", "swot"]) == 0
