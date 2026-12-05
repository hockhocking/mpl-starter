"""Template rendering engine with required-variable checking and `\\{{` escape support."""

from __future__ import annotations

import re
from mpl.models import ESCAPED_OPEN_TOKEN, PLACEHOLDER_RE, PromptDefinition


class MissingVariableError(ValueError):
    """Raised when one or more required template variables have no value or default."""


def render_prompt(
    prompt: PromptDefinition,
    values: dict[str, str] | None = None,
    *,
    strict: bool = True,
) -> str:
    """Render a `PromptDefinition` template with user-supplied values and variable defaults.

    - Escaped placeholders written as `\\{{literal}}` render as literal `{{literal}}`
      (matching the Google Sheets `Builder` tab behavior).
    - Required variables without a provided value or non-empty default raise `MissingVariableError`
      when `strict=True`.
    """
    provided = values or {}
    resolved: dict[str, str] = {}
    missing: list[str] = []

    for var in prompt.variables:
        val = provided.get(var.name)
        if val is not None and val != "":
            resolved[var.name] = str(val)
        elif var.default is not None and var.default != "":
            resolved[var.name] = str(var.default)
        elif var.required:
            missing.append(var.name)
        else:
            resolved[var.name] = ""

    if strict and missing:
        raise MissingVariableError(
            f"Missing required variable(s) for '{prompt.id}': {', '.join(missing)}"
        )

    # Also pass through extra keys if non-strict
    for k, v in provided.items():
        if k not in resolved and v is not None:
            resolved[k] = str(v)

    masked = prompt.template.replace(r"\{{", ESCAPED_OPEN_TOKEN)

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        if var_name in resolved:
            return resolved[var_name]
        return match.group(0)

    rendered = PLACEHOLDER_RE.sub(_replace, masked)
    return rendered.replace(ESCAPED_OPEN_TOKEN, "{{")
