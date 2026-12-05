"""10-dimension quality scorer and structural validator for Master Prompt Library."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from mpl.models import PromptDefinition, extract_template_placeholders


VALID_STATUSES = {"stable", "draft", "deprecated"}
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

ROLE_RE = re.compile(
    r"(<role>|<persona>|<identity>|\b(you are|act as|role:|your mandate|your mission|"
    r"architect|specialist|engineer|analyst|advisor|consultant|editor|coach|tutor|"
    r"strategist|dispatcher|orchestrator|auditor|compiler|synthesizer)\b)",
    re.IGNORECASE,
)
TASK_RE = re.compile(
    r"(##\s*(task|goal|objective|mission|purpose|process|workflow|instructions|input)|"
    r"<task>|<instructions>|<workflow>|<objective>|<system_prompt>|<execution_sandbox>|"
    r"\b(execute|create|analyze|design|build|write|review|generate|produce|turn|"
    r"conduct|identify|compare|evaluate|audit|synthesize|orchestrate|compile)\b)",
    re.IGNORECASE,
)
CONSTRAINTS_RE = re.compile(
    r"(##\s*(constraints|rules|guardrails|guidelines|boundaries)|"
    r"<constraints>|<rules>|<guardrails>|<security>|<untrusted_input_boundary>|"
    r"\b(do not|never|must|avoid|keep|ensure|strictly|prohibited|refuse|enforce|"
    r"enforcing|constraints|guardrails|boundaries|rather than guessing|without)\b)",
    re.IGNORECASE,
)
OUTPUT_RE = re.compile(
    r"(##\s*(output|format|deliverables|response)|"
    r"<output_format>|<output>|<response_format>|"
    r"\b(respond in|respond with|output format|markdown|json|table|sections)\b)",
    re.IGNORECASE,
)
AMBIGUITY_RE = re.compile(
    r"(<ambiguity_handling>|\[requires review\]|unverified_in_corpus|"
    r"\b(assumption|assumptions|clarifying|missing|ambiguous|unclear|incomplete|"
    r"unknown|if not provided|unverified|gaps|fallback|escalate|fabricate|"
    r"human confirmation)\b)",
    re.IGNORECASE,
)
SELF_CHECK_RE = re.compile(
    r"(<self_check>|<verification>|<quality_gates>|"
    r"\b(before (answering|responding|submitting|finalizing|returning|outputting|each turn)|"
    r"verify|verification|validation|check that|check silently|confirm that|"
    r"double-check|audit|self-check|validate|quality gate|quality gates|pass rate|assertion)\b)",
    re.IGNORECASE,
)
TODO_MARKER_RE = re.compile(r"^\s*(?:#|//|<!--)?\s*(?:TODO|FIXME)\s*:", re.MULTILINE)


@dataclass
class LintReport:
    prompt_id: str
    score: int
    dimensions: dict[str, int]
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


def lint_prompt(prompt: PromptDefinition) -> LintReport:
    """Compute 0-100 quality score across 10 dimensions (10 pts each) and validate invariants."""
    errors: list[str] = []
    warnings: list[str] = []
    dims: dict[str, int] = {}

    tpl = prompt.template or ""

    # 1. Role (10 pts)
    if ROLE_RE.search(tpl):
        dims["role"] = 10
    else:
        dims["role"] = 0
        warnings.append("Missing explicit persona or <role> definition.")

    # 2. Task (10 pts)
    if TASK_RE.search(tpl):
        dims["task"] = 10
    else:
        dims["task"] = 0
        warnings.append("Missing clear ## Task / <task> directive.")

    # 3. Constraints (10 pts)
    if CONSTRAINTS_RE.search(tpl):
        dims["constraints"] = 10
    else:
        dims["constraints"] = 0
        warnings.append("Missing explicit ## Constraints / <constraints> guardrails.")

    # 4. Output Format (10 pts)
    if OUTPUT_RE.search(tpl) and bool(prompt.output_format.strip()):
        dims["output_format"] = 10
    elif OUTPUT_RE.search(tpl) or bool(prompt.output_format.strip()):
        dims["output_format"] = 5
        warnings.append("Output format should appear in both template and output_format metadata.")
    else:
        dims["output_format"] = 0
        warnings.append("Missing output format specification.")

    # 5. Ambiguity Handling (10 pts)
    if AMBIGUITY_RE.search(tpl):
        dims["ambiguity_handling"] = 10
    else:
        dims["ambiguity_handling"] = 0
        warnings.append("Missing ambiguity / missing-input handling guidance.")

    # 6. Self-Check (10 pts)
    if SELF_CHECK_RE.search(tpl):
        dims["self_check"] = 10
    else:
        dims["self_check"] = 0
        warnings.append("Missing pre-response verification / self-check step.")

    # 7. Length (10 pts: >= 300 chars and <= 20,000 chars)
    tlen = len(tpl.strip())
    if 300 <= tlen <= 20000:
        dims["length"] = 10
    elif 120 <= tlen < 300:
        dims["length"] = 5
        warnings.append(f"Template is short ({tlen} chars); aim for >= 300 chars.")
    else:
        dims["length"] = 0
        warnings.append(f"Template length ({tlen} chars) outside recommended [300..20000] bounds.")

    # 8. Variables Parity (10 pts)
    found_vars = set(extract_template_placeholders(tpl))
    declared_names = [v.name for v in prompt.variables]
    declared_set = set(declared_names)
    if len(declared_names) != len(declared_set):
        errors.append("Duplicate variable definitions in `variables` list.")
    undeclared = sorted(found_vars - declared_set)
    unused = sorted(declared_set - found_vars)
    if undeclared:
        errors.append(f"Template uses undeclared placeholders: {', '.join(undeclared)}")
    if unused:
        errors.append(f"Declared variables never referenced in template: {', '.join(unused)}")
    missing_var_desc = [v.name for v in prompt.variables if not v.description.strip()]
    if not undeclared and not unused and not missing_var_desc:
        dims["variables"] = 10
    elif not undeclared and not unused:
        dims["variables"] = 5
        warnings.append(f"Variables missing descriptions: {', '.join(missing_var_desc)}")
    else:
        dims["variables"] = 0

    # 9. Metadata & Hygiene (10 pts)
    hygiene_issues: list[str] = []
    if not prompt.id or "." not in prompt.id:
        errors.append(f"Prompt ID '{prompt.id}' must use `<domain>.<slug>` format.")
        hygiene_issues.append("id")
    if not prompt.title.strip():
        errors.append("Prompt title cannot be empty.")
        hygiene_issues.append("title")
    if not prompt.category.strip():
        errors.append("Prompt category cannot be empty.")
        hygiene_issues.append("category")
    if prompt.status not in VALID_STATUSES:
        errors.append(f"Invalid status '{prompt.status}' (expected one of {sorted(VALID_STATUSES)}).")
        hygiene_issues.append("status")
    if not SEMVER_RE.match(prompt.version):
        errors.append(f"Invalid semver version '{prompt.version}'.")
        hygiene_issues.append("version")
    if not prompt.description.strip():
        warnings.append("Missing prompt description.")
        hygiene_issues.append("description")
    if TODO_MARKER_RE.search(tpl):
        warnings.append("Template contains unresolved TODO/FIXME marker.")
        hygiene_issues.append("todo")
    dims["hygiene"] = 10 if not hygiene_issues else 0

    # 10. Automated Tests / Rubrics (10 pts)
    if prompt.tests and all(bool(t.rubric) for t in prompt.tests):
        dims["tests"] = 10
    elif prompt.tests:
        dims["tests"] = 5
        warnings.append("Some test cases have empty rubric assertions.")
    else:
        dims["tests"] = 0
        warnings.append("No automated evaluation test cases defined.")

    score = sum(dims.values())
    return LintReport(
        prompt_id=prompt.id,
        score=score,
        dimensions=dims,
        errors=errors,
        warnings=warnings,
    )


def lint_library(prompts: list[PromptDefinition]) -> tuple[list[LintReport], list[str]]:
    """Lint all prompts in the library and check cross-library uniqueness."""
    global_errors: list[str] = []
    seen_ids: dict[str, str] = {}
    reports: list[LintReport] = []

    for p in prompts:
        if p.id in seen_ids:
            global_errors.append(
                f"Duplicate prompt ID '{p.id}' in '{p.source_file}' and '{seen_ids[p.id]}'."
            )
        else:
            seen_ids[p.id] = p.source_file
        reports.append(lint_prompt(p))

    return reports, global_errors
