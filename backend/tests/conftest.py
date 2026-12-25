"""Shared pytest configuration and zero-skip enforcement gate."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from faren.sandbox.docker_config import FAREN_DOCKER_BIN_ENV

_DISABLED_DOCKER_BIN: str = "/nonexistent/faren-docker-disabled-in-non-docker-tests"
_DISABLED_SECRETS_ENV_PATH: Path = Path("/nonexistent/faren-secrets-disabled-in-non-live-tests.env")

if TYPE_CHECKING:
    from _pytest.terminal import TerminalReporter


@pytest.fixture(autouse=True)
def _isolate_non_docker_tests_from_host_docker(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disable real Docker CLI access in all tests not marked with ``@pytest.mark.docker``."""
    if request.node.get_closest_marker("docker") is None:
        monkeypatch.setenv(FAREN_DOCKER_BIN_ENV, _DISABLED_DOCKER_BIN)


@pytest.fixture(autouse=True)
def _isolate_non_live_llm_tests_from_host_secrets(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Isolate non-``llm_live`` tests from host OPENROUTER_API_KEY and the secrets ``.env``."""
    if request.node.get_closest_marker("llm_live") is None:
        import faren.api.app as api_app_mod
        import faren.llm.model_config as model_config_mod
        from faren.llm.model_config import FAREN_SECRETS_PATH_ENV, OPENROUTER_API_KEY_ENV

        monkeypatch.delenv(OPENROUTER_API_KEY_ENV, raising=False)
        monkeypatch.delenv(FAREN_SECRETS_PATH_ENV, raising=False)
        monkeypatch.setattr(api_app_mod, "DEFAULT_SECRETS_ENV_PATH", _DISABLED_SECRETS_ENV_PATH)
        monkeypatch.setattr(
            model_config_mod, "DEFAULT_SECRETS_ENV_PATH", _DISABLED_SECRETS_ENV_PATH
        )


@pytest.fixture(autouse=True)
def _isolate_tests_from_host_master_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Isolate every test from host FAREN_MASTER_KEY / ~/.config/faren/master.key (M5 C4)."""
    import faren.storage.secrets as secrets_mod

    monkeypatch.delenv(secrets_mod.FAREN_MASTER_KEY_ENV, raising=False)
    monkeypatch.delenv(secrets_mod.FAREN_MASTER_KEY_PATH_ENV, raising=False)
    monkeypatch.setattr(secrets_mod, "DEFAULT_MASTER_KEY_PATH", tmp_path / "master.key")


@pytest.fixture(autouse=True)
def _isolate_tests_from_host_telegram_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Isolate EVERY test (including llm_live) from host TELEGRAM_* secrets (M7 C2)."""
    import faren.llm.model_config as model_config_mod

    monkeypatch.delenv(model_config_mod.TELEGRAM_BOT_TOKEN_ENV, raising=False)
    monkeypatch.delenv(model_config_mod.TELEGRAM_CHAT_ID_ENV, raising=False)
    monkeypatch.delenv(model_config_mod.TELEGRAM_API_BASE_URL_ENV, raising=False)
    monkeypatch.setattr(
        model_config_mod,
        "DEFAULT_TELEGRAM_SECRETS_ENV_PATH",
        _DISABLED_SECRETS_ENV_PATH,
    )


class _SkipTracker:
    """Tracks skipped test and collection reports across a pytest session."""

    def __init__(self) -> None:
        self.skipped_nodeids: list[str] = []

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped and not hasattr(report, "wasxfail"):
            self.skipped_nodeids.append(report.nodeid)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.skipped:
            self.skipped_nodeids.append(report.nodeid)


_SKIP_TRACKER_KEY: pytest.StashKey[_SkipTracker] = pytest.StashKey()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register CLI flags for test suite gates."""
    parser.addoption(
        "--allow-skips",
        action="store_true",
        default=False,
        help="Allow skipped tests without failing the pytest session.",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Register the per-session skip tracker plugin."""
    tracker = _SkipTracker()
    config.stash[_SKIP_TRACKER_KEY] = tracker
    config.pluginmanager.register(tracker, name="faren_zero_skip_tracker")


def pytest_unconfigure(config: pytest.Config) -> None:
    """Unregister the per-session skip tracker plugin."""
    tracker = config.stash.get(_SKIP_TRACKER_KEY, None)
    if tracker is not None:
        config.pluginmanager.unregister(tracker)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int | pytest.ExitCode) -> None:
    """Fail the session when any test is skipped unless --allow-skips is set."""
    allow_skips = bool(session.config.getoption("--allow-skips"))
    tracker = session.config.stash.get(_SKIP_TRACKER_KEY, None)
    skipped_count = len(tracker.skipped_nodeids) if tracker is not None else 0

    if skipped_count > 0 and not allow_skips:
        if session.exitstatus in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(
    terminalreporter: TerminalReporter,
    exitstatus: int | pytest.ExitCode,
    config: pytest.Config,
) -> None:
    """Print an explicit explanation when the zero-skip gate fails the run."""
    allow_skips = bool(config.getoption("--allow-skips"))
    tracker = config.stash.get(_SKIP_TRACKER_KEY, None)
    skipped_count = len(tracker.skipped_nodeids) if tracker is not None else 0

    if skipped_count > 0 and not allow_skips:
        terminalreporter.write_sep(
            "=",
            f"ZERO-SKIP GATE FAILED: {skipped_count} skipped test(s) detected "
            "(pass --allow-skips to permit)",
            red=True,
        )


@pytest.fixture
def unreadable_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every page behaves like a source without a page reading."""

    async def _none(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr("faren.agent.repairer.RepairerAgent.read_page", _none)
