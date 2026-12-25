"""Gated regeneration: the first step of a repair job, followed by at most two patch attempts."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from faren.agent.dom_inspector import UNTRUSTED_END, UNTRUSTED_START
from faren.agent.models import (
    ExplorerActionEnvelope,
    FinishAction,
    GiveUpAction,
    InspectAction,
    ProposeSpecAction,
    locked_action_envelope,
)
from faren.agent.repairer import (
    RepairActionEnvelope,
    RepairAttemptOutcome,
    RepairerAgent,
    RepairerService,
    RepairGiveUpAction,
    RepairProposePatchAction,
    combine_outcomes,
    find_changed_fields,
    find_misjoined_url_fields,
    find_shifted_fields,
)
from faren.fetch.snapshot_store import SnapshotStore
from faren.llm.models import AttemptRecord, RoleName, RouterResult
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult
from faren.sources.locks import SourceLockRegistry
from faren.sources.models import SnapshotBundle, SourceSpec
from faren.sources.patch import ReplaceExtractorCodeOp, SourceSpecPatch
from faren.storage.db import Database
from faren.storage.repositories import (
    ExploreSessionRepository,
    ExploreSessionRow,
    RepairAttemptRepository,
    RepairAttemptRow,
    SourceRepository,
    SourceRow,
)
from faren.testing.fixture_app import render_fixture_html
from faren.testing.forbidden_llm import ForbiddenLLM
from tests.test_agent_repairer import (
    _COMPATIBLE_DUAL_CODE,
    _SEED_URL,
    _TS0,
    _TS1,
    _V3_REDESIGN_CODE,
    _CodeExecSandboxRunner,
    _make_patch_v1_to_redesign,
    _make_schema,
    _make_spec,
    _save_html_snapshot,
    _setup_source,
)


@pytest.fixture(autouse=True)
def _pages_without_a_reading(unreadable_pages: None) -> None:
    """These tests cover sources the model cannot read (PDF, JSON, paged): stored records decide."""


_GOAL = "Track scholarship calls with deadline and stipend"
_MERGED_TITLE_CODE = _V3_REDESIGN_CODE.replace(
    '"title": link.get_text(strip=True),',
    '"title": str(code) + " " + link.get_text(strip=True),',
)
_OTHER_LIST_CODE = """from bs4 import BeautifulSoup
from urllib.parse import urljoin

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    return [
        {
            "id": "row-" + str(pos),
            "title": row.get_text(" ", strip=True),
            "deadline": row.select_one("td.grant-deadline").get_text(strip=True),
            "stipend": pos,
            "url": urljoin(doc.url, "#" + str(pos)),
        }
        for pos, row in enumerate(soup.select("tr.grant-row"))
    ]
"""


class _TwoRoleLLM:
    """Scripted client: patch attempts always give up, the Explorer follows its own script."""

    def __init__(
        self,
        explorer: Sequence[Any] = (),
        *,
        repairer: Sequence[RepairActionEnvelope] = (),
        on_explorer_call: Callable[[], Any] | None = None,
    ) -> None:
        self._explorer = list(explorer)
        self._repairer = list(repairer)
        self._on_explorer_call = on_explorer_call
        self.explorer_calls = 0
        self.repairer_calls = 0
        self.messages: list[str] = []

    async def complete_structured[T: BaseModel](
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[T],
        budget_key: str,
        **_kwargs: Any,
    ) -> RouterResult[T]:
        if role == "explorer":
            self.explorer_calls += 1
            self.messages.extend(m["content"] for m in messages)
            if self._on_explorer_call is not None:
                await self._on_explorer_call()
            item = self._explorer.pop(0)
            if isinstance(item, Exception):
                raise item
        else:
            self.repairer_calls += 1
            item = (
                self._repairer.pop(0)
                if self._repairer
                else RepairActionEnvelope(action=RepairGiveUpAction(reason="cannot patch"))
            )
        attempt = AttemptRecord(
            role=role,
            budget_key=budget_key,
            target_name="t",
            provider="fake",
            model="fake/model",
            attempt_number=1,
            status="ok",
            latency_ms=1.0,
            prompt_tokens=60,
            completion_tokens=40,
            total_tokens=100,
        )
        return RouterResult(
            role=role,
            budget_key=budget_key,
            parsed=response_model.model_validate(item.model_dump()),
            target_name="t",
            provider="fake",
            model="fake/model",
            attempts=[attempt],
            total_tokens=100,
            total_latency_ms=1.0,
        )


def _explorer_script(code: str, **propose: Any) -> list[ExplorerActionEnvelope]:
    return [
        ExplorerActionEnvelope(
            ProposeSpecAction(
                record_schema=_make_schema(),
                record_key=["id"],
                expectations=Expectations(min_records=1, min_key_overlap=0.1),
                extractor_code=code,
                **propose,
            )
        ),
        ExplorerActionEnvelope(FinishAction(reason="looks right")),
    ]


async def _regenerate(
    tmp_path: Path,
    llm: Any,
    *,
    healthy_count: int | None = None,
    new_html: str | None = None,
    sandbox_type: type[_CodeExecSandboxRunner] = _CodeExecSandboxRunner,
    **kwargs: Any,
) -> tuple[RepairAttemptOutcome, SourceSpec, dict[str, dict[str, Any]]]:
    db = Database(tmp_path / "regen.db")
    await db.initialize()
    store = SnapshotStore(tmp_path / "snapshots")
    sandbox = sandbox_type(store)
    try:

        def _save(conn: sqlite3.Connection) -> tuple[SnapshotBundle, SnapshotBundle]:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src-1",
                    name="S",
                    seed_url=_SEED_URL,
                    created_at=_TS0,
                    updated_at=_TS0,
                ),
            )
            healthy = _save_html_snapshot(
                store,
                conn,
                source_id="src-1",
                bundle_id="b-ok",
                html=render_fixture_html("v1"),
            )
            broken = _save_html_snapshot(
                store,
                conn,
                source_id="src-1",
                bundle_id="b-new",
                html=new_html or render_fixture_html("v3_redesign"),
            )
            return healthy, broken

        healthy, broken = await db.run(_save)
        spec = _make_spec()
        stored = await sandbox.run(
            SandboxRequest(run_id="ref", extractor=spec.extractor, snapshot=healthy)
        )
        records = {str(r["id"]): dict(r) for r in stored.records}
        # A record the page no longer shows: its values must never reach a prompt.
        records["GONE-77"] = {
            "id": "GONE-77",
            "title": "Archived polar research call",
            "deadline": "2026-01-05",
            "stipend": 98765,
            "url": f"{_SEED_URL}/GONE-77",
        }
        if healthy_count is not None:
            records = dict(list(records.items())[:healthy_count])
        agent = RepairerAgent(llm=llm, sandbox_runner=sandbox, snapshot_store=store)
        outcome = await agent.run_regeneration(
            source_id="src-1",
            spec=spec,
            goal=_GOAL,
            trigger_reason="empty_drift",
            broken_bundle=broken,
            broken_reader=store.open_reader(broken),
            last_healthy_bundle=healthy,
            healthy_active_keys=frozenset(records),
            healthy_active_records=records,
            **kwargs,
        )
        return outcome, spec, records
    finally:
        await db.close()


async def test_regeneration_passes_gates_and_keeps_old_spec_contract(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE))
    outcome, spec, _ = await _regenerate(tmp_path, llm)
    assert outcome.status == "succeeded", outcome.detail
    cand = outcome.candidate_spec
    assert cand is not None and outcome.patch is not None
    assert cand.version == spec.version + 1
    assert cand.record_schema == spec.record_schema
    assert cand.record_key == spec.record_key
    assert cand.expectations == spec.expectations
    assert cand.fetch_plan == spec.fetch_plan
    assert [type(op) for op in outcome.patch.operations] == [ReplaceExtractorCodeOp]
    assert outcome.detail == "regenerated_v2"
    assert outcome.llm_calls == 2
    assert outcome.total_tokens == 200


async def test_regeneration_rejected_when_title_is_merged(tmp_path: Path) -> None:
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(_MERGED_TITLE_CODE)))
    assert outcome.status == "rejected_shadow"
    assert outcome.detail.startswith("regenerated: shadow_merged_field_values")
    assert outcome.candidate_spec is None


async def test_regeneration_rejected_when_it_reads_another_list(tmp_path: Path) -> None:
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(_OTHER_LIST_CODE)))
    assert outcome.status == "rejected_shadow"
    assert "shadow_missed_visible_records (6 of 6)" in outcome.detail


_PROMO_ROWS = "".join(
    f'<tr class="promo" data-c="PROMO-{i}"><td class="t"><a href="/ads/{i}">Sponsored offer {i}'
    f'</a></td><td class="d">2027-02-0{i}</td><td class="s">{i}</td></tr>'
    for i in range(1, 8)
)
_PAGE_WITH_PROMOS = render_fixture_html("v3_redesign").replace(
    "</main>", f"<aside><table>{_PROMO_ROWS}</table></aside></main>"
)
_PROMO_SELECTORS = (
    ('card.get("data-grant-code")', 'card.get("data-c")'),
    ("td.grant-title a", "td.t a"),
    ("td.grant-deadline", "td.d"),
    ("td.grant-stipend", "td.s"),
)


async def test_regeneration_rejected_when_only_the_old_page_yields_the_right_list(
    tmp_path: Path,
) -> None:
    code = _COMPATIBLE_DUAL_CODE.replace("tr.grant-row", "tr.promo")
    for grant, promo in _PROMO_SELECTORS:
        code = code.replace(grant, promo)
    outcome, _, _ = await _regenerate(
        tmp_path, _TwoRoleLLM(_explorer_script(code)), new_html=_PAGE_WITH_PROMOS
    )
    assert outcome.status == "rejected_shadow"
    assert "shadow_missed_visible_records (6 of 6)" in outcome.detail


async def test_regeneration_held_when_most_records_are_unknown(tmp_path: Path) -> None:
    code = _V3_REDESIGN_CODE.replace('"tr.grant-row"', '"tr.grant-row, tr.promo"').replace(
        'card.get("data-grant-code")', '(card.get("data-grant-code") or card.get("data-c"))'
    )
    for grant, promo in _PROMO_SELECTORS[1:]:
        code = code.replace(grant, f"{grant}, {promo}")
    outcome, _, _ = await _regenerate(
        tmp_path, _TwoRoleLLM(_explorer_script(code)), new_html=_PAGE_WITH_PROMOS
    )
    assert outcome.status == "rejected_shadow"
    assert "unverifiable: too_many_unknown_records" in outcome.detail
    assert outcome.candidate_spec is None
    assert outcome.held_spec is not None and outcome.held_patch is not None


def _page_with_rows(count: int) -> str:
    """The redesigned fixture page, cut to its first ``count`` rows."""
    html = render_fixture_html("v3_redesign")
    head, *rows = html.split('<tr class="grant-row"')
    last, tail = rows[-1].split("</tr>", 1)
    rows[-1] = f"{last}</tr>"
    return head + "".join(f'<tr class="grant-row"{row}' for row in rows[:count]) + tail


def _page_with_known_rows(count: int) -> str:
    """The redesigned page after most of its records were replaced by new ones."""
    html = render_fixture_html("v3_redesign")
    for number in ("01", "02", "03", "04", "05", "06")[count:]:
        html = html.replace(f"SCH-2026-{number}", f"NEW-2027-{number}")
    return html


async def test_a_shortened_list_passes_when_every_visible_record_is_read(tmp_path: Path) -> None:
    """Three of seven stored records are left on the page; the other four cannot be demanded."""
    outcome, _, _ = await _regenerate(
        tmp_path, _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE)), new_html=_page_with_rows(3)
    )
    assert outcome.status == "succeeded", outcome.detail
    assert outcome.shadow_overlap_score == 1.0


@pytest.mark.parametrize(
    ("read", "detail", "held"),
    [
        # One entry may be an advert that looks like a record, so a person decides.
        (5, "unverifiable: missed_visible_records (1 of 6)", True),
        (4, "shadow_missed_visible_records (2 of 6)", False),
    ],
)
async def test_reading_part_of_the_list_never_goes_live(
    tmp_path: Path, read: int, detail: str, held: bool
) -> None:
    code = _V3_REDESIGN_CODE.replace('select("tr.grant-row")', f'select("tr.grant-row")[:{read}]')
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(code)))
    assert outcome.status == "rejected_shadow"
    assert detail in outcome.detail
    assert (outcome.held_spec is not None) is held


async def test_two_known_records_prove_code_that_reads_the_whole_list(tmp_path: Path) -> None:
    outcome, _, _ = await _regenerate(
        tmp_path,
        _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE)),
        new_html=_page_with_known_rows(2),
    )
    assert outcome.status == "succeeded", outcome.detail


@pytest.mark.parametrize(
    ("known", "code", "reason"),
    [
        (1, _V3_REDESIGN_CODE, "few_known_records_on_page (1)"),
        # Two records are little evidence, so every stored value must come back unchanged.
        (
            2,
            _V3_REDESIGN_CODE.replace("int(stipend.get_text(strip=True))", "7"),
            "few_known_records_on_page (2, fields differ)",
        ),
    ],
)
async def test_too_few_known_records_hold_the_code(
    tmp_path: Path, known: int, code: str, reason: str
) -> None:
    outcome, _, _ = await _regenerate(
        tmp_path,
        _TwoRoleLLM(_explorer_script(code)),
        new_html=_page_with_known_rows(known),
    )
    assert outcome.status == "rejected_shadow"
    assert f"unverifiable: {reason}" in outcome.detail
    assert outcome.held_spec is not None


async def test_wrong_fields_are_rejected_even_if_the_code_could_not_be_proven(
    tmp_path: Path,
) -> None:
    outcome, _, _ = await _regenerate(
        tmp_path,
        _TwoRoleLLM(_explorer_script(_MERGED_TITLE_CODE)),
        new_html=_page_with_known_rows(2),
    )
    assert "shadow_merged_field_values" in outcome.detail
    assert outcome.held_spec is None


async def test_missing_the_newest_records_is_rejected(tmp_path: Path) -> None:
    """The first two rows are new, so no stored record is missing, but their places are empty."""
    html = render_fixture_html("v3_redesign")
    for number in ("01", "02"):
        html = html.replace(f"SCH-2026-{number}", f"NEW-2027-{number}")
    code = _V3_REDESIGN_CODE.replace('select("tr.grant-row")', 'select("tr.grant-row")[2:]')
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(code)), new_html=html)
    assert outcome.status == "rejected_shadow"
    assert "shadow_incomplete_list (2 of 6)" in outcome.detail


@pytest.mark.parametrize("field", ["title", "url"])
async def test_fields_taken_from_the_neighbouring_record_are_rejected(
    tmp_path: Path, field: str
) -> None:
    code = _V3_REDESIGN_CODE.replace(
        "    return rows\n",
        f"    vals = [r['{field}'] for r in rows]\n"
        f"    return [dict(r, {field}=v) for r, v in zip(rows, vals[1:] + vals[:1])]\n",
    )
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(code)))
    assert outcome.status == "rejected_shadow"
    assert f"shadow_shifted_field_values (fields={field})" in outcome.detail


async def test_new_code_need_not_understand_the_old_page(tmp_path: Path) -> None:
    """It reads other titles there; only the new page counts for code written from scratch."""
    code = _COMPATIBLE_DUAL_CODE.replace(
        'link = card.select_one("a.announcement-link")', 'link = card.select_one("h3.none")'
    ).replace(
        "        if not (code and link",
        "        link = link or card.select_one('a')\n"
        "        if card.name == 'article':\n"
        "            link.string = 'Something else entirely'\n"
        "        if not (code and link",
    )
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(code)))
    assert outcome.status == "succeeded", outcome.detail


async def test_a_short_list_in_the_old_layout_is_not_trusted(tmp_path: Path) -> None:
    """The list was emptied and only a "latest calls" block with three records is left."""
    old = render_fixture_html("v1")
    head, *cards = old.split('<article class="announcement-card"')
    tail = cards[-1].split("</article>", 1)[1]
    teaser = "".join(f'<article class="announcement-card"{c}' for c in cards[:3])
    code = _COMPATIBLE_DUAL_CODE
    outcome, _, _ = await _regenerate(
        tmp_path, _TwoRoleLLM(_explorer_script(code)), new_html=head + teaser + tail
    )
    assert outcome.status == "rejected_shadow"
    assert "unverifiable: short_list (3 of 7, same layout)" in outcome.detail


async def test_old_overlap_rule_applies_where_witnesses_cannot_be_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("faren.agent.repairer.find_evidence", lambda *_a: None)
    outcome, _, _ = await _regenerate(
        tmp_path, _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE)), new_html=_page_with_rows(3)
    )
    assert "shadow_low_key_overlap" in outcome.detail
    assert outcome.held_spec is None


async def test_regeneration_passes_user_feedback_and_learnings_on(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE))
    outcome, _, _ = await _regenerate(tmp_path, llm, notes=("Only PhD calls", "x" * 900))
    assert outcome.status == "succeeded"
    assert "Only PhD calls" in "\n".join(llm.messages)


async def test_regeneration_uses_a_passing_proposal_without_finish(tmp_path: Path) -> None:
    propose = _explorer_script(_V3_REDESIGN_CODE)[0]
    look = ExplorerActionEnvelope(InspectAction(selector="main"))
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM([look] * 7 + [propose]))
    assert outcome.status == "succeeded", outcome.detail


class _ExplorerOutage(_CodeExecSandboxRunner):
    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.unavailable = request.run_id.startswith("exp-")
        return await super().run(request)


async def test_regeneration_reports_an_outage_during_the_explorer_step(tmp_path: Path) -> None:
    outcome, _, _ = await _regenerate(
        tmp_path, _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE)), sandbox_type=_ExplorerOutage
    )
    assert outcome.status == "failed"
    assert outcome.sandbox_unavailable is True


async def test_regeneration_skipped_with_fewer_than_two_stored_records(tmp_path: Path) -> None:
    outcome, _, _ = await _regenerate(tmp_path, ForbiddenLLM(), healthy_count=1)
    assert outcome.status == "failed"
    assert outcome.detail == "regeneration_skipped: too_few_stored_records"
    assert outcome.llm_calls == 0


async def test_regeneration_reports_explorer_failure(tmp_path: Path) -> None:
    llm = _TwoRoleLLM([ExplorerActionEnvelope(GiveUpAction(reason="no list here"))])
    outcome, _, _ = await _regenerate(tmp_path, llm, new_html=_page_with_known_rows(0))
    assert outcome.status == "failed"
    assert outcome.detail.startswith("regeneration_failed: ")
    assert outcome.total_tokens == 100


async def test_regeneration_prompt_has_goal_but_no_stored_values(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE))
    _, _, records = await _regenerate(tmp_path, llm)
    prompt = "\n".join(llm.messages)
    assert _GOAL in prompt
    assert "GONE-77" in records
    for value in ("GONE-77", "Archived polar research call", "98765"):
        assert value not in prompt


async def test_regeneration_does_not_offer_or_accept_xhr_promotion(tmp_path: Path) -> None:
    script = [
        *_explorer_script(_V3_REDESIGN_CODE, promoted_xhr_url="http://127.0.0.1:8765/api/x")[:1],
        *_explorer_script(_V3_REDESIGN_CODE),
    ]
    llm = _TwoRoleLLM(script)
    outcome, spec, _ = await _regenerate(tmp_path, llm)
    assert outcome.status == "succeeded"
    assert outcome.candidate_spec is not None
    assert outcome.candidate_spec.fetch_plan == spec.fetch_plan
    assert any("must keep its current fetch plan" in m for m in llm.messages)


# --- URL joins --------------------------------------------------------------------------------

_URL_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True, track_changes=False),
        FieldDef(name="url", type="url", required=True, track_changes=False),
    ]
)


def _urls(*urls: str) -> dict[str, dict[str, Any]]:
    return {str(i): {"id": str(i), "url": u} for i, u in enumerate(urls)}


@pytest.mark.parametrize(
    ("page", "old", "new", "flagged"),
    [
        ("https://a.org/list", "https://a.org/n/{i}", "https://a.org/list/n/{i}", True),
        ("https://a.org/list", "https://a.org/n/{i}", "https://a.org/listn/{i}", True),
        ("https://a.org/", "https://a.org/n/{i}", "https://a.org//n/{i}", True),
        ("https://a.org/list", "https://a.org/n/{i}", "https://a.org/n/{i}", False),
        ("https://a.org/list", "https://a.org/n/{i}", "https://a.org/news/item-{i}", False),
        # The new address sits below the page and only shares its last part with the old one.
        ("https://a.org/news", "https://a.org/article/{i}0", "https://a.org/news/{i}0", False),
    ],
)
def test_misjoined_urls(page: str, old: str, new: str, flagged: bool) -> None:
    healthy = _urls(*(old.format(i=i) for i in range(4)))
    cand = _urls(*(new.format(i=i) for i in range(4)))
    found = find_misjoined_url_fields(cand, healthy, _URL_SCHEMA, page_url=page, page_links=None)
    assert found == (("url",) if flagged else ())


def test_a_moved_section_that_the_page_really_links_to_is_not_misjoined() -> None:
    healthy = _urls(*(f"https://a.org/n/{i}" for i in range(4)))
    moved = [f"https://a.org/en/n/{i}" for i in range(4)]
    found = find_misjoined_url_fields(
        _urls(*moved),
        healthy,
        _URL_SCHEMA,
        page_url="https://a.org/en",
        page_links=frozenset(moved),
    )
    assert found == ()


async def test_regeneration_rejected_when_links_are_glued_to_the_page_url(tmp_path: Path) -> None:
    code = _V3_REDESIGN_CODE.replace(
        'urljoin(doc.url, str(link.get("href", "")))', 'doc.url + str(link.get("href", ""))'
    )
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(code)))
    assert outcome.status == "rejected_shadow"
    assert "shadow_misjoined_urls (fields=url)" in outcome.detail


# --- Repair job -------------------------------------------------------------------------------


def _outcome(status: Any, detail: str, **kwargs: Any) -> RepairAttemptOutcome:
    return RepairAttemptOutcome(
        status=status, detail=detail, llm_calls=2, total_tokens=70, duration_ms=5.0, **kwargs
    )


def test_combine_outcomes_sums_costs_and_keeps_the_patch_verdict() -> None:
    regen = _outcome("rejected_shadow", "regenerated: x", shadow_overlap_score=0.4)
    both = combine_outcomes(regen, _outcome("failed", "gave up"))
    assert (both.status, both.llm_calls, both.total_tokens, both.duration_ms) == (
        "failed",
        4,
        140,
        10.0,
    )
    assert both.shadow_overlap_score == 0.4
    assert both.detail == "gave up | regenerated: x"
    assert combine_outcomes(regen, _outcome("succeeded", "repaired_v2")).detail == "repaired_v2"


def test_combine_outcomes_keeps_a_held_candidate() -> None:
    spec, patch = _make_spec(), _make_patch_v1_to_redesign().action.patch  # type: ignore[union-attr]
    regen = _outcome("rejected_shadow", "unverifiable: y", held_spec=spec, held_patch=patch)
    assert combine_outcomes(regen, _outcome("failed", "gave up")).held_spec is spec
    assert combine_outcomes(_outcome("failed", "z"), regen).held_patch is patch


class _Job:
    def __init__(
        self,
        tmp_path: Path,
        llm: Any,
        sandbox: _CodeExecSandboxRunner | None = None,
        *,
        broken_html: str | None = None,
    ) -> None:
        self.broken_html = broken_html or render_fixture_html("v3_redesign")
        self.db = Database(tmp_path / "job.db")
        self.store = SnapshotStore(tmp_path / "snapshots")
        self.sandbox = sandbox or _CodeExecSandboxRunner(self.store)
        self.llm = llm
        self.service = RepairerService(
            db=self.db,
            snapshot_store=self.store,
            sandbox_runner=self.sandbox,
            llm=llm,
            lock_registry=SourceLockRegistry(),
            now_fn=lambda: _TS1,
        )

    async def run(self) -> tuple[SourceRow, list[RepairAttemptRow]]:
        await self.db.initialize()
        broken_id, healthy_id, _ = await _setup_source(
            self.db,
            self.store,
            broken_html=self.broken_html,
            healthy_html=render_fixture_html("v1"),
        )

        def _add_goal(conn: sqlite3.Connection) -> None:
            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp-1",
                    source_id="src-1",
                    state="approved",
                    goal=_GOAL,
                    feedback_note="Skip the closed calls",
                    seed_url=_SEED_URL,
                    created_at=_TS0,
                    updated_at=_TS0,
                    finished_at=_TS0,
                ),
            )

        await self.db.run(_add_goal)
        self.service.enqueue_repair(
            source_id="src-1",
            from_spec_version=1,
            broken_bundle_id=broken_id,
            trigger_reason="extract_error",
            last_healthy_bundle_id=healthy_id,
        )
        await self.service.wait_idle()
        return await self.state()

    async def state(self) -> tuple[SourceRow, list[RepairAttemptRow]]:
        def _read(conn: sqlite3.Connection) -> tuple[SourceRow, list[RepairAttemptRow]]:
            src = SourceRepository.get(conn, "src-1")
            assert src is not None
            rows = RepairAttemptRepository.list_for_source(conn, "src-1", limit=10)
            return src, sorted(rows, key=lambda r: r.attempt_number)

        return await self.db.run(_read)


async def test_job_regenerates_before_any_patch(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE))
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert source.health_state == "probation"
        assert source.graduation_state == "probation"
        assert source.active_spec_version == 2
        assert [(r.attempt_number, r.status, r.detail) for r in rows] == [
            (1, "succeeded", "regenerated_v2")
        ]
        assert rows[0].total_tokens == 200
        assert llm.repairer_calls == 0
        assert _GOAL in "\n".join(llm.messages)
        assert "Skip the closed calls" in "\n".join(llm.messages)
    finally:
        await job.db.close()


async def test_job_patches_when_the_regenerated_code_is_wrong(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_MERGED_TITLE_CODE), repairer=[_make_patch_v1_to_redesign()])
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert source.active_spec_version == 2
        assert [(r.attempt_number, r.status) for r in rows] == [(1, "succeeded")]
        assert rows[0].total_tokens == 300  # two Explorer calls and one patch call
    finally:
        await job.db.close()


async def test_job_regenerates_once_and_ends_after_two_patch_attempts(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_MERGED_TITLE_CODE))
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert source.health_state == "needs_attention"
        assert [(r.attempt_number, r.status) for r in rows] == [(1, "failed"), (2, "exhausted")]
        assert "shadow_merged_field_values" in (rows[0].detail or "")
        assert (llm.explorer_calls, llm.repairer_calls) == (2, 4)  # each give-up is contested once
        assert all(r.patch_ops_json is None for r in rows)
    finally:
        await job.db.close()


async def test_job_holds_code_it_cannot_prove(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE))
    job = _Job(tmp_path, llm, broken_html=_page_with_known_rows(1))
    try:
        source, rows = await job.run()
        assert source.health_state == "needs_attention"
        assert source.active_spec_version == 1
        assert [r.attempt_number for r in rows] == [1, 2]
        assert rows[1].status == "rejected_shadow"
        assert (rows[1].detail or "").startswith("held_for_approval: ")
        assert "unverifiable: few_known_records_on_page (1)" in (rows[1].detail or "")
        # On both rows, so that a job that is cut short does not lose the candidate.
        assert all("tr.grant-row" in (row.patch_ops_json or "") for row in rows)
    finally:
        await job.db.close()


class _OutageSandbox(_CodeExecSandboxRunner):
    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.unavailable = True
        return await super().run(request)


async def test_job_does_not_patch_after_a_sandbox_outage(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE))
    job = _Job(tmp_path, llm, _OutageSandbox(SnapshotStore(tmp_path / "snapshots")))
    try:
        source, rows = await job.run()
        assert source.health_state == "needs_attention"
        assert [r.status for r in rows] == ["failed"]
        assert llm.repairer_calls == 0
    finally:
        await job.db.close()


async def test_job_does_not_patch_when_closed(tmp_path: Path) -> None:
    job: _Job

    async def _close() -> None:
        job.service._closed = True

    llm = _TwoRoleLLM(_explorer_script(_MERGED_TITLE_CODE), on_explorer_call=_close)
    job = _Job(tmp_path, llm)
    try:
        source, _ = await job.run()
        assert llm.repairer_calls == 0
        assert source.health_state == "needs_attention"
    finally:
        await job.db.close()


@pytest.mark.parametrize("change", ["deleted", "needs_attention"])
async def test_job_does_not_patch_when_the_source_changed_meanwhile(
    tmp_path: Path, change: str
) -> None:
    job: _Job

    def _tx(conn: sqlite3.Connection) -> None:
        if change == "deleted":
            SourceRepository.delete(conn, "src-1")
        elif (src := SourceRepository.get(conn, "src-1")) is not None:
            SourceRepository.update(conn, src.model_copy(update={"health_state": change}))

    async def _change() -> None:
        await job.db.run(_tx)

    llm = _TwoRoleLLM(_explorer_script(_MERGED_TITLE_CODE), on_explorer_call=_change)
    job = _Job(tmp_path, llm)
    try:
        if change == "deleted":
            with pytest.raises(AssertionError):  # the helper finds no source to report on
                await job.run()
        else:
            await job.run()
        assert llm.repairer_calls == 0
    finally:
        await job.db.close()


async def test_explorer_exception_settles_needs_attention(tmp_path: Path) -> None:
    llm = _TwoRoleLLM([RuntimeError("provider exploded")])
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert llm.explorer_calls == 1
        assert source.health_state == "needs_attention"
        assert source.active_spec_version == 1
        assert [r.status for r in rows] == ["failed", "exhausted"]
        assert rows[0].total_tokens == 200  # the patch attempt's cost is not lost
    finally:
        await job.db.close()


async def test_spec_change_during_regeneration_is_not_committed(tmp_path: Path) -> None:
    job: _Job

    async def _change_spec() -> None:
        def _tx(conn: sqlite3.Connection) -> None:
            src = SourceRepository.get(conn, "src-1")
            assert src is not None
            if src.active_spec_version == 1:
                from faren.storage.repositories import SourceSpecRepository

                SourceSpecRepository.insert(
                    conn, "src-1", _make_spec(version=2, code=_V3_REDESIGN_CODE), created_at=_TS1
                )
                SourceRepository.update(conn, src.model_copy(update={"active_spec_version": 2}))

        await job.db.run(_tx)

    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE), on_explorer_call=_change_spec)
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert source.active_spec_version == 2
        assert rows[0].status == "failed"
        assert rows[0].detail == "aborted_due_to_concurrent_state_change"
    finally:
        await job.db.close()


async def test_latest_goal_skips_sessions_without_a_goal(tmp_path: Path) -> None:
    job = _Job(tmp_path, _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE)))
    try:
        await job.run()

        def _tx(conn: sqlite3.Connection) -> tuple[str | None, str | None]:
            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp-2",
                    source_id="src-1",
                    state="failed",
                    seed_url=_SEED_URL,
                    created_at=_TS1,
                    updated_at=_TS1,
                    finished_at=_TS1,
                ),
            )
            return (
                ExploreSessionRepository.latest_goal(conn, "src-1"),
                ExploreSessionRepository.latest_goal(conn, "nope"),
            )

        assert await job.db.run(_tx) == (_GOAL, None)
    finally:
        await job.db.close()


async def test_both_agents_are_told_where_the_known_records_stand(tmp_path: Path) -> None:
    llm = _TwoRoleLLM(_explorer_script(_MERGED_TITLE_CODE))
    seen: list[str] = []
    original = llm.complete_structured

    async def _record(**kwargs: Any) -> Any:
        if kwargs["role"] == "repairer":
            seen.append("\n".join(m["content"] for m in kwargs["messages"]))
        return await original(**kwargs)

    llm.complete_structured = _record  # type: ignore[method-assign]
    job = _Job(tmp_path, llm)
    try:
        await job.run()
        assert f"{UNTRUSTED_START} tr.grant-row {UNTRUSTED_END}" in "\n".join(llm.messages[:2])
        assert "Records known from before" in seen[0] and " tr.grant-row " in seen[0]
        assert "Skip the closed calls" in "\n".join(llm.messages)
    finally:
        await job.db.close()


async def test_explorer_may_not_give_up_while_known_records_are_visible(tmp_path: Path) -> None:
    give_up = ExplorerActionEnvelope(GiveUpAction(reason="no list here"))
    llm = _TwoRoleLLM([give_up, *_explorer_script(_V3_REDESIGN_CODE)])
    outcome, _, _ = await _regenerate(tmp_path, llm)
    assert outcome.status == "succeeded", outcome.detail
    assert any("Do not give up" in m for m in llm.messages)


async def test_explorer_is_contradicted_only_once(tmp_path: Path) -> None:
    give_up = ExplorerActionEnvelope(GiveUpAction(reason="no list here"))
    llm = _TwoRoleLLM([give_up, give_up])
    outcome, _, _ = await _regenerate(tmp_path, llm)
    assert outcome.detail.startswith("regeneration_failed: Explorer gave up")
    assert llm.explorer_calls == 2


async def test_explorer_may_give_up_when_nothing_known_is_visible(tmp_path: Path) -> None:
    llm = _TwoRoleLLM([ExplorerActionEnvelope(GiveUpAction(reason="no list here"))])
    outcome, _, _ = await _regenerate(tmp_path, llm, new_html=_page_with_known_rows(0))
    assert outcome.detail.startswith("regeneration_failed: Explorer gave up")


async def test_repairer_may_not_give_up_while_known_records_are_visible(tmp_path: Path) -> None:
    give_up = RepairActionEnvelope(action=RepairGiveUpAction(reason="no list here"))
    llm = _TwoRoleLLM(
        _explorer_script(_MERGED_TITLE_CODE), repairer=[give_up, _make_patch_v1_to_redesign()]
    )
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert source.active_spec_version == 2
        assert [r.status for r in rows] == ["succeeded"]
        assert llm.repairer_calls == 2
    finally:
        await job.db.close()


def test_a_locked_schema_is_filled_in_by_the_host() -> None:
    """The model cannot change a locked schema, so a misspelled copy of it is no reason to fail."""
    model = locked_action_envelope(_make_schema(), ["id"])
    raw = {
        "action": "propose_spec",
        "record_schema": {"label": "x", "fields": [{"nam": "id"}]},
        "extractor_code": "def extract(reader, log):\n    return []\n",
    }
    action = model.model_validate(raw).root
    assert isinstance(action, ProposeSpecAction)
    assert action.record_schema == _make_schema()
    assert action.record_key == ["id"]
    inspect = model.model_validate({"action": "inspect", "selector": "main"}).root
    assert isinstance(inspect, InspectAction)


async def test_a_patch_must_cover_the_visible_records_too(tmp_path: Path) -> None:
    """It replays the old page correctly, but reads only part of the new list."""
    code = _COMPATIBLE_DUAL_CODE.replace(
        "    return rows\n", "    return rows if soup.select('article') else rows[:4]\n"
    )
    patch = RepairActionEnvelope(
        action=RepairProposePatchAction(
            patch=SourceSpecPatch(summary="p", operations=[ReplaceExtractorCodeOp(code=code)])
        )
    )
    give_up = RepairActionEnvelope(action=RepairGiveUpAction(reason="no"))
    llm = _TwoRoleLLM(
        _explorer_script(_MERGED_TITLE_CODE), repairer=[give_up, give_up, patch, give_up, give_up]
    )
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert source.active_spec_version == 1
        assert "shadow_missed_visible_records (2 of 6)" in (rows[1].detail or "") or (
            rows[1].shadow_overlap_score == pytest.approx(4 / 6)
        )
    finally:
        await job.db.close()


async def test_a_patch_that_replays_the_old_page_needs_no_witnesses(tmp_path: Path) -> None:
    patch = RepairActionEnvelope(
        action=RepairProposePatchAction(
            patch=SourceSpecPatch(
                summary="p", operations=[ReplaceExtractorCodeOp(code=_COMPATIBLE_DUAL_CODE)]
            )
        )
    )
    give_up = RepairActionEnvelope(action=RepairGiveUpAction(reason="no"))
    llm = _TwoRoleLLM(_explorer_script(_V3_REDESIGN_CODE), repairer=[give_up, give_up, patch])
    job = _Job(tmp_path, llm, broken_html=_page_with_known_rows(1))
    try:
        source, rows = await job.run()
        assert source.active_spec_version == 2
        assert rows[1].status == "succeeded"
    finally:
        await job.db.close()


def test_row_numbers_may_move_between_records() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="no", type="str", required=True),
        ]
    )
    old = {str(i): {"id": str(i), "no": str(i)} for i in range(8)}
    new = {str(i): {"id": str(i), "no": str(i + 2)} for i in range(6)}
    assert find_shifted_fields(new, old, schema) == ()


async def test_the_explorer_hears_about_missing_records_before_it_finishes(tmp_path: Path) -> None:
    partial = _V3_REDESIGN_CODE.replace('select("tr.grant-row")', 'select("tr.grant-row")[:5]')
    llm = _TwoRoleLLM([*_explorer_script(partial)[:1], *_explorer_script(_V3_REDESIGN_CODE)])
    outcome, _, _ = await _regenerate(tmp_path, llm)
    assert outcome.status == "succeeded", outcome.detail
    assert any("1 of them is missing from the output" in m for m in llm.messages)


async def test_a_patch_that_misses_one_record_gets_another_turn(tmp_path: Path) -> None:
    def _patch(code: str) -> RepairActionEnvelope:
        return RepairActionEnvelope(
            action=RepairProposePatchAction(
                patch=SourceSpecPatch(summary="p", operations=[ReplaceExtractorCodeOp(code=code)])
            )
        )

    give_up = RepairActionEnvelope(action=RepairGiveUpAction(reason="no"))
    partial = _V3_REDESIGN_CODE.replace('select("tr.grant-row")', 'select("tr.grant-row")[:5]')
    llm = _TwoRoleLLM(
        _explorer_script(_MERGED_TITLE_CODE),
        repairer=[give_up, give_up, _patch(partial), _patch(_V3_REDESIGN_CODE)],
    )
    job = _Job(tmp_path, llm)
    try:
        source, rows = await job.run()
        assert source.active_spec_version == 2
        assert rows[1].status == "succeeded"
        assert llm.repairer_calls == 4  # the incomplete patch did not go live
    finally:
        await job.db.close()


async def test_text_decoded_with_the_wrong_charset_is_rejected(tmp_path: Path) -> None:
    """Windows quotes read as Latin-1 turn into invisible control characters."""
    code = _V3_REDESIGN_CODE.replace(
        '"title": link.get_text(strip=True),',
        '"title": link.get_text(strip=True) + (" \\x91new\\x92" if len(rows) == 1 else ""),',
    )
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(code)))
    assert outcome.status == "rejected_shadow"
    assert "shadow_misdecoded_text (fields=title)" in outcome.detail
    assert outcome.held_spec is None


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ("dict(r, title='Clean Water Doctoral Programme')", "title"),
        ("dict(r, deadline=rows[(i + 1) % len(rows)]['deadline'])", "deadline"),
    ],
)
async def test_a_field_that_changed_almost_everywhere_is_left_to_the_user(
    tmp_path: Path, change: str, field: str
) -> None:
    """One site really shifted all its dates, so this is no proof of an error, but no proof of
    correctness either."""
    code = _V3_REDESIGN_CODE.replace(
        "    return rows\n", f"    return [{change} for i, r in enumerate(rows)]\n"
    )
    outcome, _, _ = await _regenerate(tmp_path, _TwoRoleLLM(_explorer_script(code)))
    assert outcome.status == "rejected_shadow"
    assert f"unverifiable: field_changed_almost_everywhere ({field})" in outcome.detail
    assert outcome.held_spec is not None


def test_changing_values_that_are_no_sign_of_an_error() -> None:
    old: dict[str, dict[str, Any]]
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="title", type="str", required=True),
            FieldDef(name="age", type="str", required=True),
            FieldDef(name="price", type="int", required=True),
            FieldDef(name="date", type="date", required=False),
        ]
    )
    old = {
        str(i): {
            "id": str(i),
            "title": f"Galaxy survey {i}: a long subtitle",
            "age": "3 hours ago",
            "price": i,
            "date": "2026-01-01",
        }
        for i in range(4)
    }
    new = {
        key: {
            **record,
            "title": record["title"].split(":")[0],
            "age": "9 hours ago",
            "price": record["price"] + 5,
            "date": None,
        }
        for key, record in old.items()
    }
    assert find_changed_fields(new, old, schema) == ()
