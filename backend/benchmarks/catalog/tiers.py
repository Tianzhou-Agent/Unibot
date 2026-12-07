"""Catalog tiers: what is registered and installed before the measured turns, and which AINAs the turns target.

Every tier runs in its own app with its own repository: tiers never share state.

``as-shipped`` and ``R0`` register no bundled AINA (``bundled_ainas="none"``), so they measure what the host had
before the bundled first-party SE AINAs; ``R1`` adds all ten of them. The synthetic tiers ``S30``/``S100``/``S300``
are ``R1`` plus seeded synthetic packages (``synthetic.py``) up to that many registered AINAs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from tianzhou_agent_platform.aina.document.builtin import DELETE_DOCUMENT_TOOL_ID, UNIBOT_DOCUMENTS_ID
from tianzhou_agent_platform.aina.memory.builtin import UNIBOT_MEMORY_ID
from tianzhou_agent_platform.aina.schedule.builtin import UNIBOT_SCHEDULER_ID
from unibot_plugins.sekit.contracts import (  # type: ignore[import-untyped]
    CHARTER,
    REQUIREMENTS,
    ProjectCharter,
    Requirement,
    RequirementsDoc,
)

# AINA Protocol 2.0 example packages under ``examples/``.
R0_PACKAGES = (
    "expenses-aina",
    "whiteboard-aina",
    "pptist-aina",
    "code-runner-aina",
    "image-recognition-aina",
    "excalidraw-aina",
)
BUILTIN_AINAS = (UNIBOT_MEMORY_ID, UNIBOT_DOCUMENTS_ID, UNIBOT_SCHEDULER_ID)
# Package whose tools only its UI calls: never part of the model's surface.
APP_ONLY_AINA = "unibot.image-recognition"
# The bundled first-party Software Engineering AINAs (``unibot_plugins``), registered at startup with "all".
SE_AINAS = (
    "unibot.se.api",
    "unibot.se.arch",
    "unibot.se.code",
    "unibot.se.dfx",
    "unibot.se.dlv",
    "unibot.se.plan",
    "unibot.se.rel",
    "unibot.se.req",
    "unibot.se.sec",
    "unibot.se.test",
)


@dataclass(frozen=True)
class Destructive:
    """A turn that activates ``aina_id`` from the entry scope and calls a tool that asks for approval every time."""

    aina_id: str
    kind: str  # capability kind of the tool: ``builtin`` or ``mcp``
    capability_id: str
    arguments: dict[str, Any]
    # A document to create before the run, so the call succeeds (``name -> content``).
    seed_documents: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Tier:
    name: str
    description: str
    packages: tuple[str, ...]
    # AINAs a turn is routed to directly (``preferred_aina_id``).
    scoped: tuple[str, ...]
    # AINA the ``activate`` turn switches to from the entry scope.
    activate: str
    resume: Destructive
    # ``AgentSettings.bundled_ainas``: which bundled first-party AINAs the app registers at startup.
    bundled_ainas: str = "none"
    # Registered AINAs the tier reaches with seeded synthetic packages (``synthetic.py``); 0: none.
    synthetic_total: int = 0


# The SE project the R1 ``resume`` turn deletes a requirement from: a charter and one requirement, with fixed
# timestamps so the tool result (and the request that carries it) is the same on every run.
_SE_PROJECT = "bench"
_SEED_TIME = "2026-12-01T00:00:00Z"
_SE_SEED = {
    f"se/{_SE_PROJECT}/{CHARTER}": ProjectCharter(
        project_id=_SE_PROJECT,
        revision=1,
        updated_at=_SEED_TIME,
        name="Benchmark",
        description="Seeded by the static catalog benchmark.",
    ),
    f"se/{_SE_PROJECT}/{REQUIREMENTS}": RequirementsDoc(
        project_id=_SE_PROJECT,
        revision=1,
        updated_at=_SEED_TIME,
        next_requirement=2,
        requirements=[
            Requirement(
                id="REQ-001",
                created_at=_SEED_TIME,
                updated_at=_SEED_TIME,
                kind="functional",
                title="Export the audit log",
                text="The system shall export the audit log as CSV within 5 seconds for up to 100000 entries.",
            )
        ],
    ),
}
SE_RESUME = Destructive(
    aina_id="unibot.se.req",
    kind="mcp",
    capability_id="unibot.se.req.delete_requirement",
    arguments={"project_id": _SE_PROJECT, "requirement_id": "REQ-001"},
    seed_documents={
        name: json.dumps(document.model_dump(mode="json"), indent=2) for name, document in _SE_SEED.items()
    },
)


def _r1_based(name: str, description: str, synthetic_total: int = 0) -> Tier:
    return Tier(
        name=name,
        description=description,
        packages=R0_PACKAGES,
        scoped=("unibot.se.dfx", "local.excalidraw"),
        activate="unibot.se.req",
        resume=SE_RESUME,
        bundled_ainas="all",
        synthetic_total=synthetic_total,
    )


TIERS: dict[str, Tier] = {
    "as-shipped": Tier(
        name="as-shipped",
        description="The three built-in AINAs (memory, documents, scheduler); no packages.",
        packages=(),
        scoped=(UNIBOT_DOCUMENTS_ID, UNIBOT_MEMORY_ID),
        activate=UNIBOT_DOCUMENTS_ID,
        resume=Destructive(
            aina_id=UNIBOT_DOCUMENTS_ID,
            kind="builtin",
            capability_id=DELETE_DOCUMENT_TOOL_ID,
            arguments={"name": "benchmark-notes.md"},
            seed_documents={"benchmark-notes.md": "# Notes\n\nTo be deleted by the benchmark.\n"},
        ),
    ),
    "R0": Tier(
        name="R0",
        description="as-shipped plus the six AINA 2.0 example packages, registered and installed for the actor.",
        packages=R0_PACKAGES,
        scoped=("com.example.expenses", "local.excalidraw"),
        activate="com.example.expenses",
        resume=Destructive(
            aina_id="com.example.expenses",
            kind="mcp",
            capability_id="com.example.expenses.delete_expense",
            arguments={"expense_id": "exp-benchmark"},
        ),
    ),
    "R1": _r1_based("R1", "R0 plus the ten bundled first-party Software Engineering AINAs (unibot.se.*)."),
    **{
        f"S{total}": _r1_based(
            f"S{total}",
            f"R1 plus seeded synthetic AINA 2.0 packages up to {total} registered AINAs, in every lifecycle state "
            "(installed, uninstalled, suspended, disabled, revoked, app-only).",
            total,
        )
        for total in (30, 100, 300)
    },
}


def selected_tiers(names: str) -> list[Tier]:
    unknown = [name for name in names.split(",") if name not in TIERS]
    if unknown:
        raise ValueError(f"Unknown tiers {unknown}; known: {sorted(TIERS)}")
    return [TIERS[name] for name in names.split(",")]
