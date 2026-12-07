"""The delivery plan document ``se/<project>/plan/plan.json``: the WBS tasks with three-point estimates and
dependencies, the sprint plan, the risk register, the milestones and the milestone gate."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TrackedItem, TraceLink
from unibot_plugins.sekit.contracts import GateSignal

TaskStatus = Literal["todo", "in_progress", "blocked", "done"]
RiskStatus = Literal["open", "mitigating", "mitigated", "accepted", "closed"]
MilestoneStatus = Literal["planned", "at_risk", "achieved", "missed"]
GATE = "milestones"
# A risk scoring at least this (probability x impact, 1-25) is critical: it needs a mitigation plan while open.
CRITICAL_RISK_SCORE = 15
OPEN_RISK_STATUSES = frozenset({"open", "mitigating"})


class Task(TrackedItem):
    title: str = Field(min_length=1, max_length=200)
    # Three-point estimate in hours (PERT); None until estimated.
    optimistic: float | None = None
    most_likely: float | None = None
    pessimistic: float | None = None
    depends_on: list[str] = Field(default_factory=list)
    owner: str = ""
    status: TaskStatus = "todo"
    # The upstream item generate_wbs derived it from (CMP-001, DFX-001 or 'orders:GET /orders'); None by hand.
    origin: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)

    @property
    def estimated(self) -> bool:
        return self.optimistic is not None and self.most_likely is not None and self.pessimistic is not None


class Sprint(SeModel):
    id: str
    capacity_hours: float
    planned_hours: float
    task_ids: list[str] = Field(default_factory=list)


class Risk(TrackedItem):
    title: str = Field(min_length=1, max_length=300)
    probability: int = Field(ge=1, le=5)
    impact: int = Field(ge=1, le=5)
    score: int = Field(ge=1, le=25)
    category: str = ""
    owner: str = ""
    mitigation_plan: str = ""
    status: RiskStatus = "open"
    # The failure mode (FM-) or threat (THR-) import_upstream_risks imported it from; None by hand.
    origin: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)


class Milestone(TrackedItem):
    name: str = Field(min_length=1, max_length=200)
    target_date: str | None = None
    task_ids: list[str] = Field(default_factory=list)
    required: bool = True
    status: MilestoneStatus = "planned"


class PlanDoc(SeDocument):
    next_task: int = 1
    next_risk: int = 1
    next_milestone: int = 1
    tasks: list[Task] = Field(default_factory=list)
    sprints: list[Sprint] = Field(default_factory=list)
    sprint_capacity_hours: float | None = None
    risks: list[Risk] = Field(default_factory=list)
    milestones: list[Milestone] = Field(default_factory=list)
    # The milestone gate the release gate reads (contracts.STAGE_GATES), recomputed on every write.
    gates: dict[str, GateSignal] = Field(default_factory=dict)
