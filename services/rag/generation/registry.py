"""(task name, version) -> TaskSpec. Every stored record names both, so a
historical output can be traced to the exact prompt/schema builder that made it."""
from __future__ import annotations

from .grounding.judge import CLAIM_JUDGE, ENTAILMENT
from .pipeline import TaskSpec
from .tasks.qa.compact import COMPACT_MEMORY
from .tasks.qa.condense import CONDENSE, PLAN
from .tasks.qa.expand import EVIDENCE_FOLLOWUP, EXPAND_QUERY
from .tasks.qa.explain import EXPLAIN_MISTAKE
from .tasks.qa.quick import QUICK, QUICK_JUDGED, QUICK_V2, QUICK_V2_JUDGED
from .tasks.qa.recap import RECAP
from .tasks.qa.step import STEP_CHECK, STEP_PLAN, STEP_PLAN_V2, STEP_TURN
from .tasks.qa.synthesize import SYNTHESIZE
from .tasks.quiz.facts import (
    EXERCISE_EXTRACT,
    EXERCISE_EXTRACT_V2,
    FACT_EXTRACT,
    FACT_EXTRACT_V2,
)
from .tasks.quiz.verify import ITEM_SPECS, ITEM_SPECS_V2, ITEM_VERIFY, SOLVER
from .tasks.quiz.visual_plan import VISUAL_PLAN

_SPECS: dict[tuple[str, str], TaskSpec] = {}
_LATEST: dict[str, TaskSpec] = {}


def register(spec: TaskSpec, *, latest: bool = True) -> TaskSpec:
    key = (spec.name, spec.version)
    if key in _SPECS and _SPECS[key] is not spec:
        raise ValueError(f"duplicate task spec {key}")
    _SPECS[key] = spec
    if latest:
        _LATEST[spec.name] = spec
    return spec


def get(name: str, version: str | None = None) -> TaskSpec:
    try:
        return _LATEST[name] if version is None else _SPECS[(name, version)]
    except KeyError:
        raise KeyError(f"unknown task spec {name}@{version or 'latest'}") from None


def catalog() -> list[dict]:
    return [{"name": s.name, "version": s.version, "profile": s.profile.name,
             "max_new_tokens": s.max_new_tokens, "max_attempts": s.max_attempts}
            for s in sorted(_SPECS.values(), key=lambda s: (s.name, s.version))]


for _spec in (ENTAILMENT, CLAIM_JUDGE, COMPACT_MEMORY, CONDENSE, PLAN, RECAP, EXPAND_QUERY, EVIDENCE_FOLLOWUP, QUICK,
              SYNTHESIZE, STEP_PLAN, STEP_CHECK, STEP_TURN, EXPLAIN_MISTAKE, FACT_EXTRACT,
              EXERCISE_EXTRACT, SOLVER, ITEM_VERIFY, VISUAL_PLAN, *ITEM_SPECS.values()):
    register(_spec)
for _alt in (QUICK_JUDGED, QUICK_V2, QUICK_V2_JUDGED, STEP_PLAN_V2, FACT_EXTRACT_V2, EXERCISE_EXTRACT_V2,
             *ITEM_SPECS_V2.values()):
    register(_alt, latest=False)
