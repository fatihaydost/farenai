"""Guards on hand-edited extractors, tool proposals, shared images and date wording."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from faren.actions.models import missing_tool_params
from faren.agent.analyst import (
    AnalystActionProposal,
    _describe_date_moves,
    _EligibleMcpTool,
    _ground_action_proposals,
)
from faren.radar.models import ChangeEvent
from faren.sandbox.docker_config import DockerSandboxConfig
from faren.sandbox.docker_runner import DockerSandboxRunner
from tests.test_sandbox_docker_unit import _FakeSubprocess

_SCHEMA = {"properties": {"repoName": {}, "page": {}}, "required": ["repoName"]}


@pytest.mark.parametrize(
    ("arguments", "missing"),
    [
        ({}, ("repoName",)),
        ({"repoName": "  "}, ("repoName",)),
        ({"repoName": None}, ("repoName",)),
        ({"repoName": "python/cpython"}, ()),
        ({"repoName": 0}, ()),
    ],
)
def test_missing_tool_params(arguments: dict[str, Any], missing: tuple[str, ...]) -> None:
    assert missing_tool_params(_SCHEMA, arguments) == missing


def test_a_proposal_without_values_shows_the_empty_slots() -> None:
    tool = _EligibleMcpTool("mcp_1", "Wiki", "read", "", "repoName*, page", ("repoName",))
    proposal = AnalystActionProposal(
        server_id="mcp_1", tool_name="read", title="Read", rationale="r", arguments={}
    )
    grounded = _ground_action_proposals([proposal], eligible_tools=[tool], secrets=())
    assert json.loads(grounded[0].proposed_args_json) == {"repoName": ""}


def test_date_moves_are_decided_in_code() -> None:
    event = ChangeEvent(
        event_id="e",
        source_id="s",
        run_id="r",
        record_key="k",
        kind="changed",
        changed_fields=["deadline", "opens", "title"],
        before={"deadline": "2026-12-01", "opens": "2026-10-01", "title": "A"},
        after={"deadline": "2026-11-15", "opens": "2026-10-09", "title": "B"},
        created_at=datetime(2026, 12, 27, tzinfo=UTC),
    )
    assert _describe_date_moves(event, event.after) == {"deadline": "earlier", "opens": "later"}


async def test_a_pinned_image_is_found_by_id_after_latest_moved(tmp_path: Path) -> None:
    pinned, other = "sha256:" + "a" * 64, "sha256:" + "b" * 64

    async def _docker(*argv: str, **_kwargs: Any) -> _FakeSubprocess:
        # Another install rebuilt the image, so the shared tag now names a different one.
        found = pinned if argv[-1] == pinned else other
        return _FakeSubprocess(returncode=0, stdout=found.encode())

    runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=tmp_path, expected_image_id=pinned),
        lambda _bundle: None,  # type: ignore[arg-type,return-value]
        exec_fn=_docker,
    )
    assert await runner._resolve_verified_image_id() == (pinned, "")
