"""The release check's report: counts and reason codes only, never a payload.

``render_markdown`` fills ``report_template.md``, the one template file the
playground's report preview reads too. Every ``{{name}}`` in it is a key of
``fields``; nothing else is substituted.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import math

from .verdict import Verdict

TEMPLATE = Path(__file__).with_name("report_template.md")
_SHA = re.compile(r"[0-9a-f]{7,64}")
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
_MODEL = re.compile(r"[A-Za-z0-9._:/@-]{1,100}")


def candidate_label(model: str | None) -> str:
    """How a report names the candidate: a plain model id, or only that the
    system prompt changed. The prompt itself is never shown."""
    if model is None:
        return "a changed system prompt"
    return f"model `{model}`" if isinstance(model, str) and _MODEL.fullmatch(model) else "a model with an unusual name"


def _share(part: int, whole: int) -> str:
    """A percentage rounded down, so a share below a cutoff never shows as it."""
    return f"{math.floor(1000 * part / whole) / 10:g}%" if whole else "0%"


def _number(x) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


def fields(v: Verdict, *, sha: str, model: str | None) -> dict[str, str]:
    """Every value the template needs, as text. The SHA must be hex; the
    candidate is named only by ``candidate_label``."""
    if not _SHA.fullmatch(sha):
        raise ValueError("the tested commit must be a hex SHA")
    out = {
        "verdict": v.verdict, "reason": v.reason, "sha": sha, "candidate": candidate_label(model),
        "eligible": str(v.eligible), "replayed": str(v.replayed), "unreplayable": str(v.eligible - v.replayed),
        "cohort": str(v.cohort), "coverage": _share(v.cohort, v.eligible),
        "score": str(v.score), "allowance": str(v.allowance), "threshold": _number(v.threshold),
        "extra": str(v.extra), "factor": _number(v.factor), "tools_called": str(v.tools_called),
    }
    for prefix, name in (("a", "current A"), ("b", "current B"), ("c", "candidate")):
        for status, n in v.counts[name].items():
            out[f"{prefix}_{status}"] = str(n)
    return out


def render_markdown(v: Verdict, *, sha: str, model: str | None) -> str:
    values = fields(v, sha=sha, model=model)
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], TEMPLATE.read_text(encoding="utf-8"))


def render_json(v: Verdict, *, sha: str, model: str | None) -> str:
    values = fields(v, sha=sha, model=model)  # the same checks
    return json.dumps({"sha": sha, "candidate": values["candidate"], **v.to_dict(),
                       "unreplayable": v.eligible - v.replayed}, indent=2) + "\n"
