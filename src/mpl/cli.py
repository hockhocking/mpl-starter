"""Command-line interface (`mpl` / `python -m mpl`) for mpl-starter."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from mpl.evaluator import evaluate_prompts, save_eval_outcomes
from mpl.linter import lint_library, lint_prompt
from mpl.models import default_repo_root, load_library
from mpl.renderer import MissingVariableError, render_prompt
from mpl.sheets_sync import export_manifests


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mpl", description="AI Prompt Linter, Renderer & Evaluator CLI.")
    parser.add_argument("--repo-root", type=Path, default=None, help="Path to repository root.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Lint all YAML prompts and verify placeholder parity.")
    p_check.add_argument("--strict", action="store_true", help="Fail on warnings as well as errors.")
    p_check.add_argument("--min-score", type=int, default=80, help="Minimum passing quality score.")
    p_check.add_argument("--json", action="store_true", help="Output JSON report.")

    p_list = sub.add_parser("list", help="List prompts with optional category/status/tag filters.")
    p_list.add_argument("--category")
    p_list.add_argument("--status")
    p_list.add_argument("--tag")
    p_list.add_argument("--limit", type=int, default=50)

    p_search = sub.add_parser("search", help="Keyword search across prompt IDs, titles, tags, and descriptions.")
    p_search.add_argument("query")
    p_search.add_argument("--category")
    p_search.add_argument("--status")
    p_search.add_argument("--limit", type=int, default=50)

    p_show = sub.add_parser("show", help="Display metadata and template for a prompt ID.")
    p_show.add_argument("prompt_id")

    p_render = sub.add_parser("render", help="Render a prompt template with -v KEY=VALUE arguments.")
    p_render.add_argument("prompt_id")
    p_render.add_argument("-v", "--var", action="append")
    p_render.add_argument("--non-strict", action="store_true")

    p_eval = sub.add_parser("eval", help="Run automated test cases (offline assertions or --judge).")
    p_eval.add_argument("--prompt-id")
    p_eval.add_argument("--judge", action="store_true")
    p_eval.add_argument("--save", action="store_true")

    sub.add_parser("export", help="Regenerate JSON prompt manifest.")
    sub.add_parser("stats", help="Display prompt category statistics.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = args.repo_root or default_repo_root()
    prompts = load_library(root / "library" / "prompts")

    if args.command == "check":
        reports, gerrs = lint_library(prompts)
        avg = round(sum(r.score for r in reports) / len(reports), 1) if reports else 0.0
        errs = [r for r in reports if not r.ok]
        warns = [r for r in reports if r.warnings]
        if args.json:
            print(json.dumps({"total_prompts": len(reports), "avg_score": avg, "errors": len(errs) + len(gerrs)}))
        else:
            print(f"Checked {len(reports)} prompts | Avg quality: {avg}/100 | Errors: {len(errs) + len(gerrs)} | Prompts with warnings: {len(warns)}")
        if gerrs or errs or any(r.score < args.min_score for r in reports) or (args.strict and warns):
            return 1
        return 0

    if args.command == "list":
        filtered = [
            p for p in prompts
            if (not args.category or p.category.lower() == args.category.lower())
            and (not args.status or p.status.lower() == args.status.lower())
            and (not args.tag or args.tag.lower() in [t.lower() for t in p.tags])
        ]
        for p in filtered[: args.limit]:
            print(f"{p.id:38s} | {p.category:12s} | {p.title}")
        return 0

    if args.command == "search":
        terms = [t.lower() for t in args.query.split() if t.strip()]
        matches = [
            p for p in prompts
            if all(t in " ".join([p.id, p.title, p.category, p.subcategory, " ".join(p.tags), p.description]).lower() for t in terms)
        ]
        for p in matches[: args.limit]:
            print(f"{p.id:38s} | {p.category:12s} | {p.title}")
        return 0

    if args.command == "show":
        by_id = {p.id: p for p in prompts}
        if args.prompt_id not in by_id:
            return 1
        p = by_id[args.prompt_id]
        print(f"ID: {p.id}\nTitle: {p.title}\nCategory: {p.category} / {p.subcategory}\nVariables: {p.variables_summary}\n\n{p.template}")
        return 0

    if args.command == "render":
        by_id = {p.id: p for p in prompts}
        if args.prompt_id not in by_id:
            return 1
        vals = dict(pair.split("=", 1) for pair in (args.var or []) if "=" in pair)
        try:
            print(render_prompt(by_id[args.prompt_id], vals, strict=not args.non_strict))
        except MissingVariableError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0

    if args.command == "eval":
        subset = [p for p in prompts if not args.prompt_id or p.id == args.prompt_id]
        outcomes = evaluate_prompts(subset, use_judge=args.judge)
        failed = [o for o in outcomes if o.result != "PASS"]
        print(f"Executed {len(outcomes)} test case(s) across {len(subset)} prompt(s): {len(outcomes) - len(failed)} PASS, {len(failed)} FAIL")
        if args.save:
            save_eval_outcomes(outcomes, root / "exports" / "evals_latest.json")
        return 1 if failed else 0

    if args.command == "export":
        export_manifests(repo_root=root, include_cms=False)
        return 0

    if args.command == "stats":
        by_cat = Counter(p.category for p in prompts)
        print(f"Total Prompts: {len(prompts)}")
        for cat, cnt in sorted(by_cat.items(), key=lambda x: (-x[1], x[0])):
            print(f"  {cat:15s}: {cnt}")
        return 0

    return 1
