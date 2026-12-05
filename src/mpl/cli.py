"""Command-line interface (`mpl` / `python -m mpl`) for Master Prompt Library."""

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
from mpl.sheets_sync import (
    SheetDriftError,
    export_manifests,
    export_public_bundle,
    load_sync_state,
    publish_to_sheets,
    pull_from_sheets,
)


def _cmd_check(args: argparse.Namespace, root: Path) -> int:
    prompts = load_library(root / "library" / "prompts")
    reports, global_errors = lint_library(prompts)

    total = len(reports)
    avg_score = round(sum(r.score for r in reports) / total, 1) if total else 0.0
    error_reports = [r for r in reports if not r.ok]
    warn_reports = [r for r in reports if r.warnings]
    low_score = [r for r in reports if r.score < args.min_score]

    if args.json:
        print(
            json.dumps(
                {
                    "total_prompts": total,
                    "avg_score": avg_score,
                    "global_errors": global_errors,
                    "error_count": len(error_reports),
                    "warning_count": sum(len(r.warnings) for r in reports),
                    "below_min_score": [r.prompt_id for r in low_score],
                },
                indent=2,
            )
        )
    else:
        print(
            f"Checked {total} prompts | Avg quality: {avg_score}/100 | "
            f"Errors: {len(error_reports) + len(global_errors)} | "
            f"Prompts with warnings: {len(warn_reports)}"
        )
        for gerr in global_errors:
            print(f"  [ERROR] {gerr}")
        for rep in error_reports:
            for err in rep.errors:
                print(f"  [ERROR] {rep.prompt_id}: {err}")
        if args.strict:
            for rep in warn_reports:
                for w in rep.warnings:
                    print(f"  [WARN]  {rep.prompt_id}: {w}")

    if global_errors or error_reports or low_score:
        return 1
    if args.strict and warn_reports:
        return 1
    return 0


def _cmd_list(args: argparse.Namespace, root: Path) -> int:
    prompts = load_library(root / "library" / "prompts")
    filtered = []
    for p in prompts:
        if args.category and p.category.lower() != args.category.lower():
            continue
        if args.status and p.status.lower() != args.status.lower():
            continue
        if args.tag and args.tag.lower() not in [t.lower() for t in p.tags]:
            continue
        if args.ecosystem and args.ecosystem.lower() not in [t.lower() for t in p.tags]:
            continue
        filtered.append(p)

    print(f"{'ID':44s} | {'Category':12s} | {'Ver':7s} | {'Qual':4s} | Title")
    print("-" * 110)
    for p in filtered[: args.limit]:
        print(f"{p.id:44s} | {p.category:12s} | {p.version:7s} | {p.quality:4d} | {p.title}")
    print(f"\nShowing {min(len(filtered), args.limit)} of {len(filtered)} matching prompts.")
    return 0


def _cmd_search(args: argparse.Namespace, root: Path) -> int:
    prompts = load_library(root / "library" / "prompts")
    terms = [t.lower() for t in args.query.split() if t.strip()]
    matches = []
    for p in prompts:
        if args.category and p.category.lower() != args.category.lower():
            continue
        if args.status and p.status.lower() != args.status.lower():
            continue
        haystack = " ".join([p.id, p.title, p.category, p.subcategory, " ".join(p.tags), p.description]).lower()
        if all(term in haystack for term in terms):
            matches.append(p)

    for p in matches[: args.limit]:
        print(f"{p.id:44s} | {p.category:12s} | {p.title}")
    print(f"\nFound {len(matches)} matching prompt(s).")
    return 0


def _cmd_show(args: argparse.Namespace, root: Path) -> int:
    prompts = load_library(root / "library" / "prompts")
    by_id = {p.id: p for p in prompts}
    if args.prompt_id not in by_id:
        print(f"Prompt '{args.prompt_id}' not found.", file=sys.stderr)
        return 1
    p = by_id[args.prompt_id]
    rep = lint_prompt(p)
    print(f"ID:            {p.id}")
    print(f"Title:         {p.title}")
    print(f"Category:      {p.category} / {p.subcategory}")
    print(f"Version:       {p.version} ({p.status}) · Quality: {rep.score}/100")
    print(f"Source File:   library/prompts/{p.source_file}")
    print(f"Tags:          {', '.join(p.tags)}")
    print(f"Variables:     {p.variables_summary or '(none)'}")
    print(f"Output Format: {p.output_format}")
    print(f"Tests:         {len(p.tests)} scenario(s)")
    print("\n--- Template ---")
    print(p.template)
    return 0


def _cmd_render(args: argparse.Namespace, root: Path) -> int:
    prompts = load_library(root / "library" / "prompts")
    by_id = {p.id: p for p in prompts}
    if args.prompt_id not in by_id:
        print(f"Prompt '{args.prompt_id}' not found.", file=sys.stderr)
        return 1

    values: dict[str, str] = {}
    for pair in args.var or []:
        if "=" not in pair:
            print(f"Invalid -v/--var '{pair}' (expected KEY=VALUE).", file=sys.stderr)
            return 1
        k, v = pair.split("=", 1)
        values[k.strip()] = v

    try:
        rendered = render_prompt(by_id[args.prompt_id], values, strict=not args.non_strict)
    except MissingVariableError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(rendered)
    return 0


def _cmd_eval(args: argparse.Namespace, root: Path) -> int:
    prompts = load_library(root / "library" / "prompts")
    if args.prompt_id:
        prompts = [p for p in prompts if p.id == args.prompt_id]
        if not prompts:
            print(f"Prompt '{args.prompt_id}' not found.", file=sys.stderr)
            return 1

    outcomes = evaluate_prompts(prompts, use_judge=args.judge)
    passed = sum(1 for o in outcomes if o.result == "PASS")
    failed = [o for o in outcomes if o.result != "PASS"]
    print(f"Executed {len(outcomes)} test case(s) across {len(prompts)} prompt(s): {passed} PASS, {len(failed)} FAIL")
    for f in failed[:20]:
        print(f"  [FAIL] {f.prompt_id} :: {f.test_name} ({f.checks})")

    if args.save:
        state = load_sync_state(root)
        save_eval_outcomes(outcomes, root / "exports" / "evals_latest.json", state.get("spreadsheet_id", ""))
        print("Saved evaluation report to exports/evals_latest.json")

    return 1 if failed else 0


def _cmd_pull(args: argparse.Namespace, root: Path) -> int:
    res = pull_from_sheets(
        repo_root=root,
        spreadsheet_id=args.spreadsheet_id,
        dry_run=args.dry_run,
    )
    mode = " (dry-run)" if res["dry_run"] else ""
    print(
        f"Pulled from Sheet {res['spreadsheet_id']}{mode}: "
        f"{len(res['updated'])} updated, {len(res['added'])} added."
    )
    for pid in res["updated"]:
        print(f"  updated: {pid}")
    for pid in res["added"]:
        print(f"  added:   {pid}")
    return 0


def _cmd_publish(args: argparse.Namespace, root: Path) -> int:
    try:
        res = publish_to_sheets(
            repo_root=root,
            spreadsheet_id=args.spreadsheet_id,
            force=args.force,
            dry_run=args.dry_run,
        )
    except SheetDriftError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    mode = " (dry-run)" if res["dry_run"] else ""
    print(
        f"Published to Sheet {res['spreadsheet_id']}{mode}: "
        f"{res['prompts_published']} prompts, {res['variables_published']} variables, "
        f"{res['evals_published']} evals."
    )
    return 0


def _cmd_export(_args: argparse.Namespace, root: Path) -> int:
    paths = export_manifests(repo_root=root)
    for key, path in paths.items():
        print(f"Wrote {key}: {path.relative_to(root)}")
    return 0


def _cmd_export_public(args: argparse.Namespace, root: Path) -> int:
    res = export_public_bundle(args.out.resolve(), repo_root=root)
    print(
        f"Exported sanitized public bundle to {res['out_dir']}: "
        f"{res['prompts_exported']} prompts across {res['yaml_files']} YAML files "
        f"({res['variables_exported']} variables, {res['evals_exported']} evals)."
    )
    return 0


def _cmd_stats(_args: argparse.Namespace, root: Path) -> int:
    prompts = load_library(root / "library" / "prompts")
    by_cat = Counter(p.category for p in prompts)
    total_vars = sum(len(p.variables) for p in prompts)
    total_tests = sum(len(p.tests) for p in prompts)
    avg_qual = round(sum(lint_prompt(p).score for p in prompts) / len(prompts), 1) if prompts else 0.0

    print("=== Master Prompt Library Summary ===")
    print(f"Total Prompts:   {len(prompts)}")
    print(f"Total Variables: {total_vars}")
    print(f"Total Evals:     {total_tests}")
    print(f"Average Quality: {avg_qual}/100\n")

    print(f"{'Category':15s} | {'Prompts':>7s}")
    print("-" * 26)
    for cat, cnt in sorted(by_cat.items(), key=lambda x: (-x[1], x[0])):
        print(f"{cat:15s} | {cnt:7d}")

    print("\n=== Ecosystem Coverage ===")
    for eco_label, tag in [
        ("juicedUP", "juicedup"),
        ("HustleHack", "hustlehack"),
        ("ejesse.com", "ejesse-com"),
        ("Cross-Ecosystem", "cross-ecosystem"),
    ]:
        cnt = sum(1 for p in prompts if tag in [t.lower() for t in p.tags])
        print(f"{eco_label:15s} | {cnt:7d}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mpl",
        description="Master Prompt Library CLI — lint, search, render, evaluate, and sync prompts.",
    )
    parser.add_argument("--repo-root", type=Path, default=None, help="Path to repository root.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Lint all YAML prompts and verify placeholder parity.")
    p_check.add_argument("--strict", action="store_true", help="Fail on warnings as well as errors.")
    p_check.add_argument("--min-score", type=int, default=80, help="Minimum passing quality score (default: 80).")
    p_check.add_argument("--json", action="store_true", help="Output JSON report.")

    p_list = sub.add_parser("list", help="List prompts with optional category/status/tag/ecosystem filters.")
    p_list.add_argument("--category", help="Filter by category.")
    p_list.add_argument("--status", help="Filter by status (stable, draft, deprecated).")
    p_list.add_argument("--tag", help="Filter by tag.")
    p_list.add_argument("--ecosystem", help="Filter by ecosystem tag (juicedup, hustlehack, ejesse-com, cross-ecosystem).")
    p_list.add_argument("--limit", type=int, default=50, help="Maximum rows to display.")

    p_search = sub.add_parser("search", help="Keyword search across prompt IDs, titles, tags, and descriptions.")
    p_search.add_argument("query", help="Space-separated keywords (all words must match).")
    p_search.add_argument("--category", help="Optional category filter.")
    p_search.add_argument("--status", help="Optional status filter.")
    p_search.add_argument("--limit", type=int, default=50, help="Maximum results to display.")

    p_show = sub.add_parser("show", help="Display full metadata and template for a prompt ID.")
    p_show.add_argument("prompt_id", help="Canonical prompt ID (e.g. coding.code-review).")

    p_render = sub.add_parser("render", help="Render a prompt template with -v key=value arguments.")
    p_render.add_argument("prompt_id", help="Canonical prompt ID.")
    p_render.add_argument("-v", "--var", action="append", help="Variable assignment KEY=VALUE (repeatable).")
    p_render.add_argument("--non-strict", action="store_true", help="Allow missing required variables.")

    p_eval = sub.add_parser("eval", help="Run automated test cases (offline assertions or --judge).")
    p_eval.add_argument("--prompt-id", help="Evaluate only a single prompt ID.")
    p_eval.add_argument("--judge", action="store_true", help="Run live Gemini LLM-as-a-Judge (requires GEMINI_API_KEY).")
    p_eval.add_argument("--save", action="store_true", help="Write outcomes to exports/evals_latest.json.")

    p_pull = sub.add_parser("pull", help="Import edits from Google Sheets into library/prompts/*.yaml.")
    p_pull.add_argument("--spreadsheet-id", help="Override Google Spreadsheet ID.")
    p_pull.add_argument("--dry-run", action="store_true", help="Preview changes without modifying files.")

    p_pub = sub.add_parser("publish", help="Publish YAML library to Google Sheets (enforces drift guard).")
    p_pub.add_argument("--spreadsheet-id", help="Override Google Spreadsheet ID.")
    p_pub.add_argument("--force", action="store_true", help="Bypass drift guard if Sheet was edited remotely.")
    p_pub.add_argument("--dry-run", action="store_true", help="Validate drift guard without writing to Sheets.")

    sub.add_parser("export", help="Regenerate master manifest and Webflow CMS JSON exports.")

    p_exp_pub = sub.add_parser(
        "export-public",
        help="Generate sanitized MIT-licensed public starter bundle (mpl-starter) with zero proprietary IP.",
    )
    p_exp_pub.add_argument("--out", type=Path, required=True, help="Destination directory for public starter repo.")

    sub.add_parser("stats", help="Display category and ecosystem coverage statistics.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = args.repo_root or default_repo_root()

    dispatch = {
        "check": _cmd_check,
        "list": _cmd_list,
        "search": _cmd_search,
        "show": _cmd_show,
        "render": _cmd_render,
        "eval": _cmd_eval,
        "pull": _cmd_pull,
        "publish": _cmd_publish,
        "export": _cmd_export,
        "export-public": _cmd_export_public,
        "stats": _cmd_stats,
    }
    return dispatch[args.command](args, root)
