"""Approval starts the watching; exploration can use the browser, a sign-in and a new address."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from faren.agent.models import ExplorerActionEnvelope, GiveUpAction
from faren.agent.service import (
    ExploreConflictError,
    ExploreService,
    ExploreValidationError,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FetchPolicy
from faren.llm.router import RawLLMOutcome
from faren.sources.models import FetchPlan
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database
from faren.storage.repositories import SourceRepository, SourceRow, SourceSpecRepository
from faren.testing.forbidden_llm import ForbiddenLLM
from tests.test_explore_service_and_app_wiring import (
    _make_fake_explorer_router,
    _make_finish_json,
    _make_propose_json,
    _SpyPublisher,
    _StubFetcher,
    _StubSandboxRunner,
)

_URL = "https://example.org/grants"


def _say(text: str) -> RawLLMOutcome:
    return RawLLMOutcome(text=text, prompt_tokens=10, completion_tokens=10, total_tokens=20)


def _gives_up() -> RawLLMOutcome:
    return _say(ExplorerActionEnvelope(GiveUpAction(reason="only a shell")).model_dump_json())


def _succeeds() -> list[RawLLMOutcome]:
    return [_say(_make_propose_json()), _say(_make_finish_json())]


class _TieredFetcher(_StubFetcher):
    """Fails for the browser when ``browser`` is off, like a host without the browser image."""

    def __init__(self, *, browser: bool = True) -> None:
        super().__init__()
        self.browser = browser

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        if plan.tier == "browser" and not self.browser:
            self.calls.append(plan)
            raise FetchError("browser_unavailable", plan.seed_urls[0], "no image")
        return await super().fetch_plan(plan)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "add.db")
    await database.initialize()
    try:
        yield database
    finally:
        await database.close()


def _service(
    db: Database, tmp_path: Path, answers: list[RawLLMOutcome], fetcher: Any = None
) -> tuple[ExploreService, Any]:
    store = SnapshotStore(tmp_path / "snapshots")
    used = fetcher or _TieredFetcher()
    sandbox = _StubSandboxRunner()
    policy = FetchPolicy()
    orchestrator = SourceRunOrchestrator(
        db=db,
        fetcher=used,
        snapshot_store=store,
        sandbox_runner=sandbox,
        event_publisher=_SpyPublisher(),
        llm=ForbiddenLLM(),
    )
    service = ExploreService(
        db=db,
        fetcher=used,
        snapshot_store=store,
        sandbox_runner=sandbox,
        orchestrator=orchestrator,
        fetch_policy=policy,
        event_publisher=_SpyPublisher(),
        llm=_make_fake_explorer_router(answers),
    )
    return service, used


async def _save_secret(db: Database, name: str, kind: str, host: str) -> None:
    now = datetime(2026, 12, 27, tzinfo=UTC).isoformat()
    await db.run(
        lambda conn: conn.execute(
            "INSERT INTO secrets (secret_id, name, kind, ciphertext, allowed_domains_json, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"sec_{name}", name, kind, "x", f'["{host}"]', now, now),
        )
    )


async def _source(db: Database, source_id: str) -> SourceRow:
    row = await db.run(lambda conn: SourceRepository.get(conn, source_id))
    assert row is not None
    return row


async def test_first_approval_turns_the_checks_on_and_makes_one_due_now(
    db: Database, tmp_path: Path
) -> None:
    service, _ = _service(db, tmp_path, _succeeds())
    source, session = await service.start_new_source_explore(name="Grants", seed_url=_URL)
    await service.wait_for_session(session.session_id, timeout_s=5.0)
    await service.approve_session(session.session_id, schedule_interval_s=7200)
    row = await _source(db, source.source_id)
    assert row.schedule_enabled is True
    assert row.schedule_interval_s == 7200
    due = await db.run(
        lambda conn: SourceRepository.list_due_for_schedule(conn, now=datetime.now(UTC))
    )
    assert [r.source_id for r in due] == [source.source_id]


async def test_approval_can_leave_the_checks_off_and_a_later_one_keeps_the_schedule(
    db: Database, tmp_path: Path
) -> None:
    service, _ = _service(db, tmp_path, [*_succeeds(), *_succeeds()])
    source, session = await service.start_new_source_explore(name="Grants", seed_url=_URL)
    await service.wait_for_session(session.session_id, timeout_s=5.0)
    await service.approve_session(session.session_id, schedule_enabled=False)
    assert (await _source(db, source.source_id)).schedule_enabled is False

    again = await service.start_reexplore(source.source_id)
    await service.wait_for_session(again.session_id, timeout_s=5.0)
    await service.approve_session(again.session_id)
    assert (await _source(db, source.source_id)).schedule_enabled is False


async def test_automatic_reading_falls_back_to_the_browser(db: Database, tmp_path: Path) -> None:
    service, fetcher = _service(db, tmp_path, [_gives_up(), *_succeeds()])
    _, session = await service.start_new_source_explore(name="Shop", seed_url=_URL)
    done = await service.wait_for_session(session.session_id, timeout_s=5.0)
    assert done.state == "awaiting_approval", done.failure_reason
    assert [plan.tier for plan in fetcher.calls[:2]] == ["static_http", "browser"]
    assert done.candidate_spec is not None
    assert done.candidate_spec.fetch_plan.tier == "browser"


async def test_without_the_browser_the_first_failure_is_reported(
    db: Database, tmp_path: Path
) -> None:
    service, _ = _service(db, tmp_path, [_gives_up()], _TieredFetcher(browser=False))
    _, session = await service.start_new_source_explore(name="Shop", seed_url=_URL)
    done = await service.wait_for_session(session.session_id, timeout_s=5.0)
    assert done.state == "failed"
    assert done.failure_reason is not None and "only a shell" in done.failure_reason


async def test_a_chosen_reading_method_is_respected(db: Database, tmp_path: Path) -> None:
    service, fetcher = _service(db, tmp_path, [_gives_up()])
    _, session = await service.start_new_source_explore(
        name="Shop", seed_url=_URL, fetch_tier="static_http"
    )
    done = await service.wait_for_session(session.session_id, timeout_s=5.0)
    assert done.state == "failed"
    assert [plan.tier for plan in fetcher.calls] == ["static_http"]


async def test_a_saved_sign_in_is_used_from_the_first_read_and_kept(
    db: Database, tmp_path: Path
) -> None:
    await _save_secret(db, "portal", "cookie", "example.org")
    refs = {"Cookie": "portal"}
    service, fetcher = _service(db, tmp_path, [_gives_up(), *_succeeds()])
    source, session = await service.start_new_source_explore(
        name="Members", seed_url=_URL, secret_header_refs=refs
    )
    failed = await service.wait_for_session(session.session_id, timeout_s=5.0)
    assert failed.state == "failed"
    # The browser cannot send a saved sign-in, so it is no fallback here.
    assert [plan.tier for plan in fetcher.calls] == ["static_http"]
    assert fetcher.calls[0].secret_header_refs == refs

    retry = await service.start_reexplore(source.source_id)
    await service.wait_for_session(retry.session_id, timeout_s=5.0)
    await service.approve_session(retry.session_id)
    spec = await db.run(lambda conn: SourceSpecRepository.get_active(conn, source.source_id))
    assert spec is not None and spec.fetch_plan.secret_header_refs == refs


@pytest.mark.parametrize(
    ("host", "refs", "tier"),
    [
        ("other.example", {"Cookie": "portal"}, None),
        ("example.org", {"Cookie": "missing"}, None),
        ("example.org", {"Cookie": "portal"}, "browser"),
    ],
)
async def test_an_unusable_sign_in_is_refused_before_anything_is_stored(
    db: Database, tmp_path: Path, host: str, refs: dict[str, str], tier: Any
) -> None:
    await _save_secret(db, "portal", "cookie", host)
    service, fetcher = _service(db, tmp_path, [])
    with pytest.raises(ExploreValidationError):
        await service.start_new_source_explore(
            name="Members", seed_url=_URL, secret_header_refs=refs, fetch_tier=tier
        )
    assert await db.run(SourceRepository.list_all) == []
    assert fetcher.calls == []


async def test_a_wrong_address_can_be_corrected_until_approval(
    db: Database, tmp_path: Path
) -> None:
    fixed = "https://www.example.edu/calls"
    service, fetcher = _service(
        db, tmp_path, [_gives_up(), *_succeeds()], _TieredFetcher(browser=False)
    )
    source, session = await service.start_new_source_explore(name="example.org", seed_url=_URL)
    await service.wait_for_session(session.session_id, timeout_s=5.0)

    retry = await service.start_reexplore(source.source_id, seed_url=fixed)
    await service.wait_for_session(retry.session_id, timeout_s=5.0)
    corrected = await _source(db, source.source_id)
    # The name was the suggestion for the old site, so it follows the address.
    assert (corrected.seed_url, corrected.name) == (fixed, "example.edu")
    assert fetcher.calls[-1].seed_urls == [fixed]

    await service.approve_session(retry.session_id)
    with pytest.raises(ExploreConflictError):
        await service.start_reexplore(source.source_id, seed_url=_URL)
