# `mpl-starter` — AI Prompt Linter, Renderer & Starter Library

Open-source Python CLI (`mpl`) + **41 tested, 100/100-scored starter prompts** (161 typed variables, 58 evaluation rubrics) across Coding, Business, Analysis, Writing, Research, Learning, Creative, Productivity, and Meta-Prompting.

## Quick Start

```bash
pip install -e ".[dev]"

# Lint all YAML prompts across 10 quality dimensions (0-100)
python -m mpl check --strict

# Search and inspect prompts
python -m mpl search "code review"
python -m mpl show coding.code-review

# Render a prompt template with variables
python -m mpl render analysis.swot \
  -v subject="Developer CLI Launch" \
  -v context="Open-core SaaS developer tool" \
  -v goal="Prioritize Q1 growth channels"

# Run deterministic evaluation suite
python -m mpl eval
```

## 10-Dimension Prompt Quality Linter

Every prompt in `library/prompts/*.yaml` is scored `0–100` (10 pts per dimension):
1. **Role** — Explicit expert persona
2. **Task** — Clear `## Task` objective and step-by-step process
3. **Constraints** — Explicit guardrails & negative constraints
4. **Output Format** — Structured response specification
5. **Ambiguity Handling** — Explicit handling of missing or uncertain context
6. **Self-Check** — Pre-response verification instruction
7. **Length** — Scoped template length (`300–20,000` chars)
8. **Variables** — Exact 1:1 parity between `{{variable}}` placeholders and variable specs
9. **Hygiene** — `<domain>.<slug>` ID, valid semver, clean status
10. **Tests** — Automated evaluation test cases & rubric assertions

---

## Want the Full Pro Vault & Multi-Agent Workflows?

`mpl-starter` is the open-source Community Edition. Explore the full ecosystem:

- **[prompts.ejesse.com](https://prompts.ejesse.com/)** — Master Prompt Library & Skills SST Web Workbench
- **[ejesse.com](https://www.ejesse.com)** — AI Architecture, Guides & Ecosystem Hub
- **HustleHack Pro** — 138-Card CO-STAR Strategy Deck & Stack Synergy Engine
- **juicedUP Enterprise** — Production Zero-Trust System Directives, B2B Automation & Multi-Agent Orchestration

## License

MIT — see [LICENSE](LICENSE).
