"""Unit tests for template rendering, `\\{{` escaping, and the 10-dimension linter."""

import pytest
from mpl.linter import lint_prompt
from mpl.models import PromptDefinition, TestCaseSpec, VariableSpec, bump_patch_version
from mpl.renderer import MissingVariableError, render_prompt


def _make_sample_prompt(**overrides) -> PromptDefinition:
    base = dict(
        id="coding.sample-audit",
        title="Sample Code Audit",
        category="Coding",
        subcategory="Review",
        tags=["coding", "build"],
        description="Audits a code snippet for defects and edge cases.",
        version="1.0.0",
        status="stable",
        output_format="Markdown with Summary and Findings table",
        variables=[
            VariableSpec(
                name="code",
                required=True,
                default=None,
                description="Source code to review",
                example="def add(a, b): return a + b",
            ),
            VariableSpec(
                name="language",
                required=False,
                default="Python",
                description="Programming language",
                example="TypeScript",
            ),
        ],
        template=(
            "You are a principal software security engineer.\n\n"
            "## Task\n"
            "Review the {{language}} snippet below and identify bugs or edge cases:\n"
            "```\n{{code}}\n```\n"
            "Preserve literal mustache syntax such as \\{{escaped_token}} in examples.\n\n"
            "## Constraints\n"
            "- Never invent line numbers; cite exact expressions.\n"
            "- If context is missing or ambiguous, state your assumptions explicitly.\n\n"
            "## Output format\n"
            "Respond in Markdown with a Summary and a Findings table.\n\n"
            "Before answering, verify that every finding references concrete code."
        ),
        tests=[
            TestCaseSpec(
                name="basic-python",
                inputs={"code": "x = 1 / 0"},
                rubric=["Flags ZeroDivisionError clearly"],
            )
        ],
    )
    base.update(overrides)
    return PromptDefinition(**base)


def test_render_with_defaults_and_escaped_braces() -> None:
    prompt = _make_sample_prompt()
    out = render_prompt(prompt, {"code": "print('hi')"})
    assert "Review the Python snippet" in out
    assert "print('hi')" in out
    assert "{{escaped_token}}" in out


def test_render_missing_required_variable_raises() -> None:
    prompt = _make_sample_prompt()
    with pytest.raises(MissingVariableError, match="code"):
        render_prompt(prompt, {})


def test_linter_scores_100_on_well_formed_prompt() -> None:
    prompt = _make_sample_prompt()
    rep = lint_prompt(prompt)
    assert rep.ok
    assert rep.score == 100
    assert rep.warnings == []


def test_linter_catches_undeclared_placeholder() -> None:
    prompt = _make_sample_prompt(variables=[])
    rep = lint_prompt(prompt)
    assert not rep.ok
    assert any("undeclared placeholders" in err for err in rep.errors)


def test_bump_patch_version() -> None:
    assert bump_patch_version("1.0.0") == "1.0.1"
    assert bump_patch_version("2.4.9") == "2.4.10"
