"""sekit: safe ids, trace links and suspects, reference scans, document ownership and locks."""

from __future__ import annotations

import asyncio

import pytest

from unibot_plugins.sekit import (
    ProjectStore,
    SeError,
    TraceLink,
    document_lock,
    find_references,
    make_link,
    require_artifact_id,
    safe_segment,
    suspect_links,
)
from unibot_plugins.sekit.contracts import Requirement, diff_requirements


@pytest.mark.parametrize("value", ["shop", "a", "payments-v2", "1.4.0", "2.0.0-rc.1", "sprint_3", "x" * 64])
def test_safe_segments(value: str) -> None:
    assert safe_segment(value, label="id") == value


@pytest.mark.parametrize(
    "value", ["", "Shop", "../etc", "a..b", "a/b", "a\\b", "-a", ".a", "x" * 65, "a b", "é", "a\nb"]
)
def test_unsafe_segments_are_refused(value: str) -> None:
    with pytest.raises(SeError, match="invalid"):
        safe_segment(value, label="project_id")


def test_artifact_ids() -> None:
    assert require_artifact_id("REQ-001", ["REQ"], label="id") == "REQ-001"
    assert require_artifact_id("FM-1234", ["DFX", "SLO", "FM"], label="id") == "FM-1234"
    for bad in ("REQ-1", "req-001", "REQ-001/x", "DFX-001"):
        with pytest.raises(SeError):
            require_artifact_id(bad, ["REQ"], label="id")


def test_suspect_links_report_changed_and_missing_targets() -> None:
    links = [
        make_link("REQ-001", stage="req", versions={"REQ-001": 2}),
        make_link("REQ-002", stage="req", versions={"REQ-002": 1}),
        make_link("REQ-003", stage="req", versions={"REQ-003": 1}),
        TraceLink(target="REQ-004", stage="req", target_version=None),
    ]

    suspects = suspect_links("DFX-001", links, {"REQ-001": 2, "REQ-002": 3, "REQ-004": 1})

    assert [(item.target, item.reason, item.linked_version, item.current_version) for item in suspects] == [
        ("REQ-002", "changed", 1, 3),
        ("REQ-003", "missing", 1, None),
        ("REQ-004", "changed", None, 1),  # linked while it did not exist
    ]


def test_find_references_walks_values_and_keys() -> None:
    document = {"scope": {"requirement_ids": ["REQ-001", "REQ-002"]}, "map": {"REQ-002": 1}, "text": "REQ-002 x"}

    assert find_references(document, "REQ-002") == ["$.scope.requirement_ids[1]", "$.map.REQ-002"]
    assert find_references(document, "REQ-009") == []


def test_requirement_diff_ignores_bookkeeping() -> None:
    def requirement(item_id: str, text: str, version: int = 1) -> Requirement:
        return Requirement(id=item_id, kind="functional", title=item_id, text=text, version=version)

    old = [requirement("REQ-001", "The a shall b."), requirement("REQ-002", "The c shall d.")]
    new = [
        requirement("REQ-001", "The a shall b.", version=4),
        requirement("REQ-002", "The c shall e."),
        requirement("REQ-003", "x"),
    ]

    diff = diff_requirements(old, new)

    assert [item.id for item in diff.added] == ["REQ-003"]
    assert diff.removed == []
    assert [(item.id, item.fields) for item in diff.modified] == [("REQ-002", ["text"])]


def test_each_aina_writes_only_its_own_documents() -> None:
    req = ProjectStore(host=None, project_id="shop", owner="unibot.se.req")  # type: ignore[arg-type]
    dfx = ProjectStore(host=None, project_id="shop", owner="unibot.se.dfx")  # type: ignore[arg-type]
    rel = ProjectStore(host=None, project_id="shop", owner="unibot.se.rel")  # type: ignore[arg-type]

    req._require_owner("project.json")  # noqa: SLF001
    req._require_owner("req/baselines/v1.json")  # noqa: SLF001
    dfx._require_owner("dfx/dfx-report.md")  # noqa: SLF001
    rel._require_owner("release/CHANGELOG.md")  # noqa: SLF001
    for store, path in (
        (dfx, "req/requirements.json"),
        (rel, "dfx/dfx.json"),
        (req, "release/REL-1.0.0.json"),
        (req, "feedback/CHG-001.json"),
    ):
        with pytest.raises(SeError, match="another AINA owns it"):
            store._require_owner(path)  # noqa: SLF001


def test_each_design_aina_writes_only_its_own_documents() -> None:
    arch, api, sec = (
        ProjectStore(host=None, project_id="shop", owner=f"unibot.se.{name}")  # type: ignore[arg-type]
        for name in ("arch", "api", "sec")
    )

    for store, path in (
        (arch, "arch/architecture.json"),
        (arch, "arch/adrs/ADR-001.json"),
        (arch, "arch/diagrams/container.md"),
        (api, "api/specs/orders.json"),
        (api, "api/snapshots/orders@1.0.0.json"),
        (sec, "sec/sec.json"),
        (sec, "sec/threat-model.md"),
        (sec, "feedback/CHG-001.json"),  # security requirements proposed to unibot.se.req
    ):
        store._require_owner(path)  # noqa: SLF001
    for store, path in (
        (arch, "api/specs/orders.json"),
        (api, "arch/architecture.json"),
        (sec, "arch/architecture.json"),
        (sec, "req/requirements.json"),
        (arch, "feedback/CHG-001.json"),
        (api, "sec/sec.json"),
        (arch, "architecture.json"),
    ):
        with pytest.raises(SeError, match="another AINA owns it"):
            store._require_owner(path)  # noqa: SLF001


class _Documents:
    """An in-memory Host API documents scope."""

    def __init__(self, documents: dict[str, str]) -> None:
        self.documents = documents

    async def document(self, name: str) -> dict[str, str] | None:
        return {"name": name, "content": self.documents[name]} if name in self.documents else None

    async def put_document(self, name: str, content: str) -> None:
        self.documents[name] = content

    async def delete_document(self, name: str) -> None:
        self.documents.pop(name)


def test_delivery_owns_its_folder_and_shares_the_create_only_feedback_folder() -> None:
    documents = _Documents({"se/shop/feedback/CHG-001.json": "{}"})
    dlv, sec, req = (
        ProjectStore(host=documents, project_id="shop", owner=f"unibot.se.{name}")  # type: ignore[arg-type]
        for name in ("dlv", "sec", "req")
    )

    for path in ("delivery/delivery.json", "delivery/manifest.json", "delivery/closure.json", "feedback/CHG-002.json"):
        dlv._require_owner(path)  # noqa: SLF001
    for path in ("req/requirements.json", "release/REL-1.0.0.json", "test/test.json", "project.json"):
        with pytest.raises(SeError, match="another AINA owns it"):
            dlv._require_owner(path)  # noqa: SLF001
    with pytest.raises(SeError, match="another AINA owns it"):
        sec._require_owner("delivery/closure.json")  # noqa: SLF001

    async def scenario() -> None:
        await dlv.write_text("feedback/CHG-002.json", '{"title": "new"}')
        await sec.write_text("feedback/CHG-003.json", '{"title": "newer"}')
        for store, path in ((dlv, "feedback/CHG-001.json"), (sec, "feedback/CHG-002.json"),
                            (dlv, "feedback/CHG-003.json")):  # fmt: skip
            with pytest.raises(SeError, match="already exists; .* only adds new files under feedback/"):
                await store.write_text(path, "{}")
        with pytest.raises(SeError, match="does not delete"):
            await dlv.delete("feedback/CHG-002.json")
        with pytest.raises(SeError, match="another AINA owns it"):
            await req.write_text("feedback/CHG-004.json", "{}")
        await dlv.write_text("delivery/handover-runbook.md", "v1")
        await dlv.write_text("delivery/handover-runbook.md", "v2")  # its own folder is not create-only

    asyncio.run(scenario())

    assert documents.documents == {
        "se/shop/feedback/CHG-001.json": "{}",
        "se/shop/feedback/CHG-002.json": '{"title": "new"}',
        "se/shop/feedback/CHG-003.json": '{"title": "newer"}',
        "se/shop/delivery/handover-runbook.md": "v2",
    }


def test_store_refuses_unsafe_project_ids_and_calls_without_a_superbot_context() -> None:
    with pytest.raises(SeError, match="invalid"):
        ProjectStore(host=None, project_id="../x", owner="unibot.se.req")  # type: ignore[arg-type]
    with pytest.raises(SeError, match="must be called by Superbot"):
        ProjectStore.for_call({}, "shop", owner="unibot.se.req")


def test_document_locks_are_per_document_and_per_event_loop() -> None:
    async def locks() -> tuple[asyncio.Lock, asyncio.Lock, asyncio.Lock]:
        return document_lock("p", "a.json"), document_lock("p", "a.json"), document_lock("p", "b.json")

    first, same, other = asyncio.run(locks())
    again, _, _ = asyncio.run(locks())

    assert first is same and first is not other
    assert again is not first


def test_one_writer_at_a_time_per_document() -> None:
    order: list[str] = []

    async def writer(name: str) -> None:
        async with document_lock("p", "a.json"):
            order.append(f"{name}:start")
            await asyncio.sleep(0)
            order.append(f"{name}:end")

    async def both() -> None:
        await asyncio.gather(writer("one"), writer("two"))

    asyncio.run(both())

    assert order == ["one:start", "one:end", "two:start", "two:end"]
