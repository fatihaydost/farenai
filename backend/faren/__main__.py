"""CLI entrypoint for running FarenAI's localhost-only FastAPI server."""

from __future__ import annotations

import argparse
import asyncio
import math
import socket
import sys
from collections.abc import Sequence
from pathlib import Path
from types import FrameType
from typing import Any

import uvicorn
from fastapi import FastAPI

from faren.api.app import create_app
from faren.api.security import ALLOWED_LOOPBACK_HOSTS
from faren.api.sse import EventBus
from faren.hosting import (
    SALT_FILENAME,
    HostingConfigError,
    HostingSettings,
    SessionSigner,
    load_or_create_salt,
)
from faren.storage.db import resolve_default_db_path
from faren.storage.instance_lock import (
    INSTANCE_LOCK_FILENAME,
    DataDirInstanceLock,
    InstanceLockError,
)

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8000
DEFAULT_FIXTURE_PORT: int = 8765
DEFAULT_HEARTBEAT_INTERVAL_S: float = 5.0
DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S: int = 2


def _probe_app_instance_locks(state: Any) -> None:
    """Fail fast with ``InstanceLockError`` before uvicorn lifespan logs a traceback (m4)."""
    raw_db_path: Any = getattr(state, "db_path", None)
    resolved_db_path = raw_db_path if isinstance(raw_db_path, Path) else resolve_default_db_path()
    data_dir = (
        None
        if str(resolved_db_path) == ":memory:"
        else resolved_db_path.expanduser().resolve().parent
    )
    if data_dir is not None:
        lock = DataDirInstanceLock(data_dir / INSTANCE_LOCK_FILENAME)
        try:
            lock.acquire()
        finally:
            lock.release()

    raw_run_dir: Any = getattr(state, "sandbox_run_base_dir", None)
    if isinstance(raw_run_dir, Path):
        resolved_run_dir = raw_run_dir.expanduser().resolve()
        if data_dir is None or not resolved_run_dir.is_relative_to(data_dir):
            run_lock = DataDirInstanceLock(resolved_run_dir / INSTANCE_LOCK_FILENAME)
            try:
                run_lock.acquire()
            finally:
                run_lock.release()


class _FarenUvicornServer(uvicorn.Server):
    """Uvicorn server subclass that closes active SSE streams promptly on exit signals."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self._loop: asyncio.AbstractEventLoop | None = None

    def _get_app_state(self) -> Any | None:
        return getattr(self.config.app, "state", None)

    def _close_event_streams(self) -> None:
        state = self._get_app_state()
        if state is None:
            return
        state.shutting_down = True
        event_bus: EventBus | None = getattr(state, "event_bus", None)
        if event_bus is not None:
            event_bus.close_all()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        state = self._get_app_state()
        if state is not None:
            state.shutting_down = False
            state.startup_lock_error = None
            state.server = self
            _probe_app_instance_locks(state)
        try:
            await super().startup(sockets=sockets)
        except SystemExit:
            lock_err: Any = (
                getattr(state, "startup_lock_error", None) if state is not None else None
            )
            if isinstance(lock_err, InstanceLockError):
                raise lock_err from None
            raise

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        super().handle_exit(sig, frame)
        state = self._get_app_state()
        if state is not None:
            state.shutting_down = True
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._close_event_streams)
            except RuntimeError:
                pass
        else:
            self._close_event_streams()

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._close_event_streams()
        try:
            await super().shutdown(sockets=sockets)
        finally:
            state = self._get_app_state()
            if state is not None and getattr(state, "server", None) is self:
                state.server = None


def validate_bind_host(host: str) -> str:
    """Validate that the requested bind address is strictly loopback in v1."""
    normalized = host.lower() if host.isascii() else ""
    if normalized not in ALLOWED_LOOPBACK_HOSTS:
        allowed = ", ".join(sorted(ALLOWED_LOOPBACK_HOSTS))
        raise ValueError(
            f"Refusing non-loopback bind host {host!r}; FarenAI v1 binds strictly to loopback "
            f"addresses ({allowed})."
        )
    return normalized


def _parse_host_arg(value: str) -> str:
    try:
        return validate_bind_host(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_port_arg(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid port {value!r}; expected integer 1..65535"
        ) from exc
    if not (1 <= port <= 65535):
        raise argparse.ArgumentTypeError(f"Port {port} out of range; expected 1..65535")
    return port


def _parse_heartbeat_arg(value: str) -> float:
    try:
        interval = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid heartbeat interval {value!r}; expected positive number"
        ) from exc
    if not math.isfinite(interval) or interval <= 0.0:
        raise argparse.ArgumentTypeError(
            f"Heartbeat interval must be a positive finite number, got {value!r}"
        )
    return interval


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for ``python -m faren`` and the ``faren`` CLI."""
    parser = argparse.ArgumentParser(
        prog="faren",
        description="Run FarenAI's localhost-only FastAPI server.",
    )
    parser.add_argument(
        "--host",
        type=_parse_host_arg,
        default=DEFAULT_HOST,
        help=f"Loopback bind host (default: {DEFAULT_HOST}; non-loopback binds are refused).",
    )
    parser.add_argument(
        "--port",
        type=_parse_port_arg,
        default=DEFAULT_PORT,
        help=f"TCP port to listen on (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Optional SQLite DB path (defaults to FAREN_DB_PATH or XDG data directory).",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=_parse_heartbeat_arg,
        default=DEFAULT_HEARTBEAT_INTERVAL_S,
        help=f"SSE heartbeat interval in seconds (default: {DEFAULT_HEARTBEAT_INTERVAL_S}).",
    )

    subparsers = parser.add_subparsers(dest="command")
    demo_parser = subparsers.add_parser(
        "demo",
        help="Run FarenAI API alongside the local breakable scholarship fixture server.",
        description=(
            "Seed the local M1 scholarship demo source idempotently and run FarenAI's API "
            "alongside the standalone breakable scholarship fixture server on loopback."
        ),
    )
    demo_parser.add_argument(
        "--host",
        type=_parse_host_arg,
        default=argparse.SUPPRESS,
        help=f"Loopback bind host (default: {DEFAULT_HOST}; non-loopback binds are refused).",
    )
    demo_parser.add_argument(
        "--port",
        type=_parse_port_arg,
        default=argparse.SUPPRESS,
        help=f"FarenAI API TCP port (default: {DEFAULT_PORT}).",
    )
    demo_parser.add_argument(
        "--fixture-port",
        type=_parse_port_arg,
        default=DEFAULT_FIXTURE_PORT,
        help=(
            f"Standalone scholarship fixture server TCP port "
            f"(default: {DEFAULT_FIXTURE_PORT}; must differ from --port)."
        ),
    )
    demo_parser.add_argument(
        "--db-path",
        type=Path,
        default=argparse.SUPPRESS,
        help="Optional SQLite DB path (defaults to FAREN_DB_PATH or XDG data directory).",
    )
    demo_parser.add_argument(
        "--heartbeat-interval",
        type=_parse_heartbeat_arg,
        default=argparse.SUPPRESS,
        help=f"SSE heartbeat interval in seconds (default: {DEFAULT_HEARTBEAT_INTERVAL_S}).",
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="Run a self-hosted FarenAI behind a password.",
        description=(
            "Serve the API and the built interface from one address. Needs FAREN_PASSWORD and "
            "FAREN_PUBLIC_URL. Meant for the Compose setup in deploy/."
        ),
    )
    serve_parser.add_argument(
        "--bind",
        default="0.0.0.0",
        help="Address to listen on (default: 0.0.0.0, inside the container).",
    )

    sandbox_parser = subparsers.add_parser(
        "sandbox",
        help="Manage FarenAI's hardened Docker sandbox image.",
        description="Build and manage FarenAI's locked-inputs Docker sandbox image.",
    )
    sandbox_subparsers = sandbox_parser.add_subparsers(
        dest="sandbox_command",
        required=True,
    )
    sandbox_build_parser = sandbox_subparsers.add_parser(
        "build",
        help="Build the locked-inputs faren-sandbox Docker image.",
        description=(
            "Build FarenAI's hardened Docker sandbox image from pinned inputs, run the "
            "build-time license allowlist audit, and print the built tag and Image ID."
        ),
    )
    sandbox_build_parser.add_argument(
        "--tag",
        type=str,
        default=None,
        help=(
            "Docker image tag to build (defaults to faren-sandbox:<short-git-sha>, "
            "or faren-sandbox:dev outside git)."
        ),
    )
    sandbox_build_parser.add_argument(
        "--no-cache",
        action="store_true",
        default=False,
        help="Disable Docker layer cache during image build.",
    )
    sandbox_build_parser.add_argument(
        "--no-persist-id",
        action="store_true",
        default=False,
        help="Do not write the built Image ID to the data directory pin file.",
    )

    browser_parser = subparsers.add_parser(
        "browser",
        help="Manage FarenAI's isolated faren-browser (Playwright/Chromium) image.",
        description="Build and manage FarenAI's locked-inputs faren-browser Docker image.",
    )
    browser_subparsers = browser_parser.add_subparsers(
        dest="browser_command",
        required=True,
    )
    browser_build_parser = browser_subparsers.add_parser(
        "build",
        help="Build the locked-inputs faren-browser Docker image.",
        description=(
            "Build FarenAI's isolated Playwright/Chromium faren-browser image from pinned "
            "inputs, run the build-time license allowlist audit, and print the built tag "
            "and Image ID."
        ),
    )
    browser_build_parser.add_argument(
        "--tag",
        type=str,
        default=None,
        help=(
            "Docker image tag to build (defaults to faren-browser:<short-git-sha>, "
            "or faren-browser:dev outside git)."
        ),
    )
    browser_build_parser.add_argument(
        "--no-cache",
        action="store_true",
        default=False,
        help="Disable Docker layer cache during image build.",
    )
    browser_build_parser.add_argument(
        "--no-persist-id",
        action="store_true",
        default=False,
        help="Do not write the built Image ID to the data directory pin file.",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and validate CLI arguments for ``python -m faren`` and ``faren demo``."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "command", None) == "demo" and args.port == args.fixture_port:
        parser.error(
            f"Demo --port ({args.port}) and --fixture-port ({args.fixture_port}) must be distinct."
        )
    return args


def _run_browser_build(args: argparse.Namespace) -> None:
    """Handle ``faren browser build`` and persist the Image ID next to the database."""
    from faren.browser.config import BROWSER_IMAGE_ID_FILENAME
    from faren.browser.image_builder import BrowserImageBuildError, build_browser_image

    persist_path: Path | None = None
    if not args.no_persist_id:
        target_db = args.db_path if args.db_path is not None else resolve_default_db_path()
        if str(target_db) != ":memory:":
            persist_path = target_db.expanduser().resolve().parent / BROWSER_IMAGE_ID_FILENAME

    try:
        built = build_browser_image(
            tag=args.tag,
            no_cache=args.no_cache,
            persist_image_id_path=persist_path,
        )
    except BrowserImageBuildError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"Built browser image: {built.tag}")
    print(f"Image ID: {built.image_id}")
    if persist_path is not None:
        print(f"Persisted Image ID: {persist_path}")


def _run_serve(args: argparse.Namespace) -> None:
    """Handle ``faren serve``: the only mode that listens beyond loopback, always signed in."""
    db_path: Path = args.db_path if args.db_path is not None else resolve_default_db_path()
    try:
        settings = HostingSettings.from_env()
        salt = load_or_create_salt(db_path.expanduser().resolve().parent / SALT_FILENAME)
    except (HostingConfigError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    run_dir = settings.run_dir
    app = create_app(
        db_path=db_path,
        heartbeat_interval_s=args.heartbeat_interval,
        bind_port=args.port,
        enable_scheduler=True,
        sandbox_run_base_dir=run_dir / "sandbox" if run_dir is not None else None,
        browser_run_base_dir=run_dir / "browser" if run_dir is not None else None,
        session_signer=SessionSigner(settings.password, salt),
        public_origins=settings.public_origins,
        ui_dir=settings.ui_dir,
    )
    _run_server(app, host=args.bind, port=args.port)


def _run_server(app: FastAPI, *, host: str, port: int) -> None:
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        timeout_graceful_shutdown=DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S,
    )
    server = _FarenUvicornServer(config)
    try:
        server.run()
    except InstanceLockError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def main(argv: Sequence[str] | None = None) -> None:
    """Parse CLI arguments and launch the server, demo launcher, sandbox or browser CLI."""
    args = parse_args(argv)
    if getattr(args, "command", None) == "demo":
        from faren.demo import run_demo

        try:
            run_demo(
                host=args.host,
                port=args.port,
                fixture_port=args.fixture_port,
                db_path=args.db_path,
                heartbeat_interval_s=args.heartbeat_interval,
            )
        except InstanceLockError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        return

    if getattr(args, "command", None) == "sandbox":
        if getattr(args, "sandbox_command", None) == "build":
            from faren.sandbox.image_builder import (
                SANDBOX_IMAGE_ID_FILENAME,
                SandboxImageBuildError,
                build_sandbox_image,
            )
            from faren.storage.db import resolve_default_db_path

            persist_path: Path | None = None
            if not args.no_persist_id:
                target_db = args.db_path if args.db_path is not None else resolve_default_db_path()
                if str(target_db) != ":memory:":
                    persist_path = (
                        target_db.expanduser().resolve().parent / SANDBOX_IMAGE_ID_FILENAME
                    )

            try:
                built = build_sandbox_image(
                    tag=args.tag,
                    no_cache=args.no_cache,
                    persist_image_id_path=persist_path,
                )
            except SandboxImageBuildError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc
            print(f"Built sandbox image: {built.tag}")
            print(f"Image ID: {built.image_id}")
            if persist_path is not None:
                print(f"Persisted Image ID: {persist_path}")
            return

    if getattr(args, "command", None) == "browser":
        if getattr(args, "browser_command", None) == "build":
            _run_browser_build(args)
            return

    if getattr(args, "command", None) == "serve":
        _run_serve(args)
        return

    app = create_app(
        db_path=args.db_path,
        heartbeat_interval_s=args.heartbeat_interval,
        bind_port=args.port,
        enable_scheduler=True,
    )
    _run_server(app, host=args.host, port=args.port)


__all__ = [
    "DEFAULT_FIXTURE_PORT",
    "DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT_S",
    "DEFAULT_HEARTBEAT_INTERVAL_S",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "_FarenUvicornServer",
    "build_parser",
    "main",
    "parse_args",
    "validate_bind_host",
]


if __name__ == "__main__":
    main()
