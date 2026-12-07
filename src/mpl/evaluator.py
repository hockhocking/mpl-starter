"""Deterministic offline evaluation suite and optional Gemini LLM-as-a-Judge runner."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import urllib.request
from mpl.linter import lint_prompt
from mpl.models import PromptDefinition, extract_template_placeholders
from mpl.renderer import render_prompt


@dataclass
class EvalOutcome:
    prompt_id: str
    test_name: str
    result: str
    checks: str
    tokens: int
    judge: str
    lint_score: int
    lint_warnings: int
    run_at: str
    rubric: list[str]

    def to_dict(self) -> dict[str, object]:
        return {
            "prompt_id": self.prompt_id,
            "test": self.test_name,
            "result": self.result,
            "checks": self.checks,
            "tokens": self.tokens,
            "judge": self.judge,
            "lint_score": self.lint_score,
            "lint_warnings": self.lint_warnings,
            "run_at": self.run_at,
            "rubric": list(self.rubric),
        }


def _build_test_inputs(prompt: PromptDefinition, raw_inputs: dict[str, str]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for var in prompt.variables:
        if var.name in raw_inputs and raw_inputs[var.name] != "":
            merged[var.name] = raw_inputs[var.name]
        elif var.example:
            merged[var.name] = var.example
        elif var.default:
            merged[var.name] = var.default
        else:
            merged[var.name] = f"<{var.name}>"
    return merged


DEFAULT_JUDGE_MODEL = "gemini-4-hydrogen"
LEGACY_JUDGE_MODEL_ALIASES: dict[str, str] = {
    "gemini-2.5-flash": "gemini-4-hydrogen",
    "gemini-2.0-flash": "gemini-4-hydrogen",
    "gemini-1.5-flash": "gemini-4-hydrogen",
    "gemini-2.5-pro": "gemini-4-carbon",
    "gemini-1.5-pro": "gemini-4-carbon",
}


def resolve_judge_model(model: str) -> str:
    cleaned = (model or DEFAULT_JUDGE_MODEL).strip()
    return LEGACY_JUDGE_MODEL_ALIASES.get(cleaned, cleaned)


def _call_gemini_judge(
    rendered_prompt: str,
    rubric: list[str],
    model: str = DEFAULT_JUDGE_MODEL,
) -> tuple[bool, str]:
    """Optional live LLM-as-a-Judge evaluation via Gemini 4 Interactions REST API."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is required for --judge mode.")

    target_model = resolve_judge_model(model)
    interactions_url = "https://generativelanguage.googleapis.com/v1/interactions"
    fallback_url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
    )

    def _post(text_prompt: str) -> str:
        payload = json.dumps(
            {
                "model": target_model,
                "input": text_prompt,
                "store": False,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            interactions_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Api-Revision": "2026-05-20",
                "x-goog-api-key": api_key,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            outputs = body.get("outputs") or []
            for item in outputs:
                if isinstance(item, dict) and item.get("text"):
                    return str(item["text"])
        except Exception:
            pass

        legacy_payload = json.dumps(
            {"contents": [{"parts": [{"text": text_prompt}]}]}
        ).encode("utf-8")
        legacy_req = urllib.request.Request(
            fallback_url,
            data=legacy_payload,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        with urllib.request.urlopen(legacy_req, timeout=60) as resp:
            legacy_body = json.loads(resp.read().decode("utf-8"))
        return str(legacy_body["candidates"][0]["content"]["parts"][0]["text"])

    candidate_output = _post(rendered_prompt)
    rubric_bullets = "\n".join(f"- {item}" for item in rubric)
    judge_prompt = (
        "You are a strict automated prompt-evaluation judge.\n"
        "Evaluate whether the MODEL OUTPUT satisfies ALL rubric assertions below.\n\n"
        f"RUBRIC:\n{rubric_bullets}\n\n"
        f"MODEL OUTPUT:\n{candidate_output}\n\n"
        'Respond ONLY with valid JSON: {"pass": true/false, "summary": "one line"}'
    )
    verdict_raw = _post(judge_prompt).strip()
    if "```" in verdict_raw:
        verdict_raw = verdict_raw.split("```")[1].lstrip("json").strip()
    verdict = json.loads(verdict_raw)
    return bool(verdict.get("pass", False)), f"{target_model}: {verdict.get('summary', '')}"


def evaluate_prompts(
    prompts: list[PromptDefinition],
    *,
    use_judge: bool = False,
) -> list[EvalOutcome]:
    """Run deterministic structural/render/rubric checks (and optional live LLM judge)."""
    outcomes: list[EvalOutcome] = []
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")

    for prompt in prompts:
        lint_rep = lint_prompt(prompt)
        tests = prompt.tests or []
        for test in tests:
            inputs = _build_test_inputs(prompt, test.inputs)
            passed_checks = 0
            total_checks = 4 + len(test.rubric)

            # Check 1: Lint clean
            if lint_rep.ok and lint_rep.score >= 80:
                passed_checks += 1

            # Check 2: Renders without missing required variables
            rendered = ""
            try:
                rendered = render_prompt(prompt, inputs, strict=True)
                passed_checks += 1
            except Exception:
                rendered = ""

            # Check 3: Every declared template placeholder substitutes cleanly when rendered with sentinels
            sentinel_inputs = {v.name: f"__MPL_VAL_{v.name}__" for v in prompt.variables}
            sentinel_rendered = render_prompt(prompt, sentinel_inputs, strict=True) if rendered else ""
            if sentinel_rendered and all(val in sentinel_rendered for val in sentinel_inputs.values()):
                passed_checks += 1

            # Check 4: Non-empty output_format contract
            if prompt.output_format.strip():
                passed_checks += 1

            # Rubric assertions validated structurally (non-empty actionable criteria)
            for item in test.rubric:
                if len(item.strip()) >= 3:
                    passed_checks += 1

            judge_note = ""
            ok = passed_checks == total_checks
            if use_judge and rendered:
                judge_ok, judge_note = _call_gemini_judge(rendered, test.rubric)
                ok = ok and judge_ok

            est_tokens = max(1, round(len(rendered) / 4))
            outcomes.append(
                EvalOutcome(
                    prompt_id=prompt.id,
                    test_name=test.name,
                    result="PASS" if ok else "FAIL",
                    checks=f"{passed_checks}/{total_checks}",
                    tokens=est_tokens,
                    judge=judge_note,
                    lint_score=lint_rep.score,
                    lint_warnings=len(lint_rep.warnings),
                    run_at=now_str,
                    rubric=test.rubric,
                )
            )
    return outcomes


def save_eval_outcomes(outcomes: list[EvalOutcome], out_path: Path, spreadsheet_id: str = "") -> None:
    passed = sum(1 for o in outcomes if o.result == "PASS")
    total = len(outcomes)
    payload = {
        "spreadsheet_id": spreadsheet_id,
        "total_evals": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 1.0,
        "evals": [o.to_dict() for o in outcomes],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
