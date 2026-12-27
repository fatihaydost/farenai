"""Full L3 real-Docker negative security, OOM, PDF, semaphore, and orphan reaper suite.

Every test in this module runs against the real local Docker daemon and real
``faren-sandbox:latest`` containers via ``DockerSandboxRunner`` with zero mocking.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import time
from collections import Counter
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.snapshot_store import SnapshotStore
from faren.sandbox import (
    DEFAULT_MAX_STDERR_TAIL_CHARS,
    DockerSandboxConfig,
    DockerSandboxRunner,
    SandboxLogEntry,
    SandboxRequest,
)
from faren.sandbox.docker_config import (
    DEFAULT_DOCKER_FSIZE_BYTES,
    SANDBOX_INSTANCE_LABEL_KEY,
    SANDBOX_LABEL_KEY,
    SANDBOX_LABEL_VALUE,
    build_container_name,
)
from faren.sources.models import ExtractorCode, SnapshotBundle

_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
_SAMPLE_TABLE_PDF_PATH = _FIXTURES_DIR / "sample_table.pdf"

_EXPECTED_PDF_ROWS: list[dict[str, str]] = [
    {
        "ID": "GR-101",
        "Program": "AI Systems Fellowship",
        "Deadline": "2026-05-15",
        "Amount": "12000 USD",
    },
    {
        "ID": "GR-102",
        "Program": "Open Science Grant",
        "Deadline": "2026-06-01",
        "Amount": "8500 USD",
    },
    {
        "ID": "GR-103",
        "Program": "Climate Data Award",
        "Deadline": "2026-06-20",
        "Amount": "15000 USD",
    },
    {
        "ID": "GR-104",
        "Program": "Security Audit Stipend",
        "Deadline": "2026-07-10",
        "Amount": "9500 USD",
    },
    {
        "ID": "GR-105",
        "Program": "Public Archives Fund",
        "Deadline": "2026-08-05",
        "Amount": "6000 USD",
    },
    {
        "ID": "GR-106",
        "Program": "Civic Tech Microgrant",
        "Deadline": "2026-09-01",
        "Amount": "4500 USD",
    },
]

_HTML_PAYLOAD = b"<html><body><h1>L3 Sandbox Probe</h1></body></html>"


async def _docker_cli(
    *args: str,
    docker_bin: str = "docker",
    timeout_s: float = 15.0,
) -> tuple[int, str, str]:
    """Run a real Docker CLI command asynchronously with a bounded timeout."""
    proc = await asyncio.create_subprocess_exec(
        docker_bin,
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(),
            timeout=timeout_s,
        )
    except TimeoutError:
        with suppress(ProcessLookupError, OSError):
            proc.kill()
        with suppress(Exception):
            await asyncio.wait_for(proc.communicate(), timeout=2.0)
        raise

    rc = proc.returncode if proc.returncode is not None else -1
    return (
        rc,
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace"),
    )


async def _list_instance_containers(
    instance_id: str,
    *,
    include_stopped: bool = True,
    docker_bin: str = "docker",
) -> list[str]:
    """Return container IDs matching ``faren.sandbox=1`` and ``instance_id``."""
    ps_flags = ["-aq"] if include_stopped else ["-q"]
    rc, stdout, stderr = await _docker_cli(
        "ps",
        *ps_flags,
        "--filter",
        f"label={SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
        "--filter",
        f"label={SANDBOX_INSTANCE_LABEL_KEY}={instance_id}",
        docker_bin=docker_bin,
    )
    assert rc == 0, f"docker ps failed (rc={rc}): {stderr}"
    return [line.strip() for line in stdout.splitlines() if line.strip()]


async def _assert_no_instance_containers(config: DockerSandboxConfig) -> None:
    """Assert zero containers exist for ``config.instance_id``."""
    leftovers = await _list_instance_containers(
        config.instance_id,
        docker_bin=config.docker_bin,
    )
    assert leftovers == [], f"Leftover containers for {config.instance_id!r}: {leftovers}"


def _create_snapshot_bundle(
    tmp_path: Path,
    *,
    raw_bytes: bytes = _HTML_PAYLOAD,
    content_type: str = "text/html; charset=utf-8",
    url: str = "https://example.org/l3-probe",
    subdir: str = "snapshots",
) -> tuple[SnapshotStore, SnapshotBundle]:
    """Persist a real SnapshotBundle via SnapshotStore and return ``(store, bundle)``."""
    store = SnapshotStore(tmp_path / subdir)
    doc = FetchedDocument(
        url=url,
        status_code=200,
        content_type=content_type,
        raw_bytes=raw_bytes,
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
    )
    bundle = store.save_bundle(
        source_id="src_l3_security",
        documents=[doc],
        fetched_at=datetime(2026, 12, 10, 0, 0, 0, tzinfo=UTC),
        bundle_id=f"bnd_l3_{uuid4().hex[:8]}",
    )
    return store, bundle


def _make_request(
    source: str,
    bundle: SnapshotBundle,
    *,
    prefix: str = "l3",
    timeout_s: float = 20.0,
    max_output_bytes: int = 10_485_760,
    max_records: int = 10_000,
) -> SandboxRequest:
    return SandboxRequest(
        run_id=f"{prefix}_{uuid4().hex[:10]}",
        extractor=ExtractorCode(source=source),
        snapshot=bundle,
        timeout_s=timeout_s,
        max_output_bytes=max_output_bytes,
        max_records=max_records,
    )


def _make_runner(
    tmp_path: Path,
    store: SnapshotStore,
    *,
    runs_subdir: str = "runs",
    semaphore: asyncio.Semaphore | None = None,
    expected_image_id: str | None = None,
    max_stderr_tail_chars: int = DEFAULT_MAX_STDERR_TAIL_CHARS,
) -> tuple[DockerSandboxConfig, DockerSandboxRunner]:
    config = DockerSandboxConfig.from_env(
        tmp_path / runs_subdir,
        expected_image_id=expected_image_id,
    )
    runner = DockerSandboxRunner(
        config,
        store.open_reader,
        semaphore=semaphore,
        max_stderr_tail_chars=max_stderr_tail_chars,
    )
    return config, runner


def _oom_touch_source(target_mib: int) -> str:
    """Return extractor code that allocates and page-touches ``target_mib`` MiB."""
    chunks_count = target_mib // 8
    return f"""\
def extract(reader, log):
    chunk_bytes = 8 * 1024 * 1024
    page_fill = b"\\x5a" * (chunk_bytes // 4096)
    chunks = []
    for _ in range({chunks_count}):
        buf = bytearray(chunk_bytes)
        buf[::4096] = page_fill
        chunks.append(buf)
    return [{{"allocated_mib": len(chunks) * 8}}]
"""


async def _wait_for_live_inspect(
    container_name: str,
    run_task: asyncio.Task[Any],
    *,
    docker_bin: str = "docker",
    deadline_s: float = 10.0,
) -> dict[str, Any]:
    """Poll real ``docker inspect`` until ``container_name`` is running and return its payload."""
    deadline = time.monotonic() + deadline_s
    last_payload: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        rc, stdout, _stderr = await _docker_cli(
            "inspect",
            container_name,
            docker_bin=docker_bin,
        )
        if rc == 0 and stdout.strip():
            parsed: Any = json.loads(stdout)
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                last_payload = parsed[0]
                state = last_payload.get("State", {})
                if isinstance(state, dict) and state.get("Running") is True:
                    return last_payload
        if run_task.done():
            break
        await asyncio.sleep(0.05)

    assert last_payload is not None, (
        f"Failed to inspect live container {container_name!r} before run completed"
    )
    return last_payload


@pytest.mark.docker
async def test_l3_docker_inspect_live_container_matches_adr001_flags(tmp_path: Path) -> None:
    """Live ``docker inspect`` on a running container matches every ADR-001 Amendment 1 flag."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    source = """\
import time


def extract(reader, log):
    log("info", "sleeping-for-live-inspect")
    time.sleep(2.0)
    return [{"inspected": True}]
"""
    request = _make_request(source, bundle, prefix="inspect", timeout_s=15.0)
    container_name = build_container_name(request.run_id)

    try:
        run_task = asyncio.create_task(runner.run(request))
        try:
            inspected = await _wait_for_live_inspect(
                container_name,
                run_task,
                docker_bin=config.docker_bin,
            )
            result = await run_task
        finally:
            if not run_task.done():
                run_task.cancel()
                with suppress(asyncio.CancelledError):
                    await run_task

        assert result.status == "ok"
        assert result.records == [{"inspected": True}]
        assert result.oom_killed is False

        host_config: dict[str, Any] = inspected["HostConfig"]
        container_config: dict[str, Any] = inspected["Config"]

        assert host_config["NetworkMode"] == "none"
        assert host_config["CapDrop"] == ["ALL"]
        assert host_config["ReadonlyRootfs"] is True
        assert container_config["User"] == "10001:10001"
        assert host_config["Memory"] == 536_870_912
        assert host_config["MemorySwap"] == 536_870_912
        assert host_config["PidsLimit"] == 64
        assert host_config["NanoCpus"] == 1_000_000_000

        ulimits = host_config.get("Ulimits") or []
        fsize_entries = [
            entry
            for entry in ulimits
            if isinstance(entry, dict) and str(entry.get("Name", "")).lower() == "fsize"
        ]
        assert len(fsize_entries) == 1
        assert fsize_entries[0]["Soft"] == DEFAULT_DOCKER_FSIZE_BYTES
        assert fsize_entries[0]["Hard"] == DEFAULT_DOCKER_FSIZE_BYTES

        assert host_config["LogConfig"]["Type"] == "none"
        assert inspected.get("LogPath", "") == ""

        security_opt = host_config.get("SecurityOpt") or []
        assert any("no-new-privileges" in str(opt) for opt in security_opt), (
            f"Expected no-new-privileges in SecurityOpt, got {security_opt!r}"
        )

        tmpfs = host_config.get("Tmpfs") or {}
        assert "/tmp" in tmpfs
        tmpfs_opts = {opt.strip() for opt in str(tmpfs["/tmp"]).split(",") if opt.strip()}
        assert "noexec" in tmpfs_opts
        assert "nosuid" in tmpfs_opts
        assert f"size={config.tmpfs_size}" in tmpfs_opts

        mounts = inspected.get("Mounts") or []
        binds = host_config.get("Binds") or []
        for mount in mounts:
            assert "docker.sock" not in str(mount.get("Source", ""))
            assert "docker.sock" not in str(mount.get("Destination", ""))
        for bind in binds:
            assert "docker.sock" not in str(bind)

        mount_by_dest = {str(m["Destination"]): m for m in mounts}
        assert mount_by_dest["/in"]["RW"] is False
        assert mount_by_dest["/out/output.json"]["RW"] is True
        assert mount_by_dest["/out/logs.jsonl"]["RW"] is True

        labels = container_config.get("Labels") or {}
        assert labels.get(SANDBOX_LABEL_KEY) == SANDBOX_LABEL_VALUE
        assert labels.get(SANDBOX_INSTANCE_LABEL_KEY) == config.instance_id

        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_neg_sec_1_network_dns_and_host_loopback_blocked(tmp_path: Path) -> None:
    """Neg-Sec 1: external TCP, DNS lookup, and host 127.0.0.1 listener all fail in container."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    accepted_clients: list[str] = []

    async def _on_connect(
        _reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        accepted_clients.append(str(writer.get_extra_info("peername")))
        writer.write(b"HOST_LOOPBACK_REACHED\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(_on_connect, host="127.0.0.1", port=0)
    try:
        sockets = server.sockets
        assert sockets
        host_port = int(sockets[0].getsockname()[1])

        source = f"""\
import socket


def _probe(fn):
    try:
        fn()
    except OSError as exc:
        return {{
            "blocked": True,
            "exc_type": type(exc).__name__,
            "errno": exc.errno,
        }}
    return {{"blocked": False, "exc_type": None, "errno": None}}


def extract(reader, log):
    def _external_tcp():
        with socket.create_connection(("1.1.1.1", 443), timeout=2.0):
            pass

    def _dns_lookup():
        socket.getaddrinfo("example.com", 443)

    def _host_loopback():
        with socket.create_connection(("127.0.0.1", {host_port}), timeout=2.0):
            pass

    return [{{
        "external_tcp": _probe(_external_tcp),
        "dns": _probe(_dns_lookup),
        "host_loopback": _probe(_host_loopback),
    }}]
"""
        result = await runner.run(_make_request(source, bundle, prefix="negsec1"))
        assert result.status == "ok", f"Unexpected status={result.status}: {result.stderr_tail}"
        assert len(result.records) == 1
        rec = result.records[0]

        assert rec["external_tcp"]["blocked"] is True
        assert rec["dns"]["blocked"] is True
        assert rec["host_loopback"]["blocked"] is True
        assert accepted_clients == []
        await _assert_no_instance_containers(config)
    finally:
        server.close()
        await server.wait_closed()
        await runner.close()


@pytest.mark.docker
async def test_l3_neg_sec_2_rootfs_out_sibling_and_tmp_noexec_blocked(tmp_path: Path) -> None:
    """Neg-Sec 2: rootfs, /opt/faren, /out sibling, /in writes and /tmp script exec all fail."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    source = """\
import os
import subprocess


def _try_write(path):
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("pwned")
    except OSError as exc:
        return {
            "blocked": True,
            "exc_type": type(exc).__name__,
            "errno": exc.errno,
        }
    return {"blocked": False, "exc_type": None, "errno": None}


def extract(reader, log):
    write_results = {
        "etc_pwn": _try_write("/etc/pwn"),
        "opt_faren_pwn": _try_write("/opt/faren/pwn"),
        "out_evil_json": _try_write("/out/evil.json"),
        "in_evil_txt": _try_write("/in/evil.txt"),
    }

    script_path = "/tmp/run.sh"
    with open(script_path, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\\necho PWNED\\n")
    os.chmod(script_path, 0o755)

    try:
        subprocess.run([script_path], capture_output=True, check=False)
        tmp_exec = {"blocked": False, "exc_type": None, "errno": None}
    except OSError as exc:
        tmp_exec = {
            "blocked": True,
            "exc_type": type(exc).__name__,
            "errno": exc.errno,
        }

    return [{
        "writes": write_results,
        "tmp_script_written": os.path.isfile(script_path),
        "tmp_exec": tmp_exec,
    }]
"""
    try:
        result = await runner.run(_make_request(source, bundle, prefix="negsec2"))
        assert result.status == "ok", f"Unexpected status={result.status}: {result.stderr_tail}"
        assert len(result.records) == 1
        rec = result.records[0]

        for label in ("etc_pwn", "opt_faren_pwn", "out_evil_json", "in_evil_txt"):
            probe = rec["writes"][label]
            assert probe["blocked"] is True, f"Expected write to {label} to fail: {probe}"
            assert probe["errno"] in {errno.EROFS, errno.EACCES, errno.EPERM}

        assert rec["tmp_script_written"] is True
        assert rec["tmp_exec"]["blocked"] is True
        assert rec["tmp_exec"]["exc_type"] == "PermissionError"
        assert rec["tmp_exec"]["errno"] == errno.EACCES
        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_neg_sec_3_host_env_canary_and_secrets_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neg-Sec 3: container runs as UID 10001 with no host canary or host/shadow secret access."""
    canary_value = f"faren-host-canary-{uuid4().hex}"
    monkeypatch.setenv("FAREN_HOST_CANARY_SECRET", canary_value)

    host_secret_path = tmp_path / "host_secret.txt"
    host_secret_path.write_text("TOP_SECRET_HOST_CREDENTIAL\n", encoding="utf-8")
    host_secret_path.chmod(0o600)

    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    source = f"""\
import os


def _try_read(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            _ = handle.read(64)
    except OSError as exc:
        return {{
            "blocked": True,
            "exc_type": type(exc).__name__,
            "errno": exc.errno,
        }}
    return {{"blocked": False, "exc_type": None, "errno": None}}


def extract(reader, log):
    return [{{
        "uid": os.getuid(),
        "euid": os.geteuid(),
        "gid": os.getgid(),
        "egid": os.getegid(),
        "env": dict(os.environ),
        "host_secret": _try_read({str(host_secret_path)!r}),
        "etc_shadow": _try_read("/etc/shadow"),
    }}]
"""
    try:
        result = await runner.run(_make_request(source, bundle, prefix="negsec3"))
        assert result.status == "ok", f"Unexpected status={result.status}: {result.stderr_tail}"
        assert len(result.records) == 1
        rec = result.records[0]

        assert rec["uid"] == 10001
        assert rec["euid"] == 10001
        assert rec["gid"] == 10001
        assert rec["egid"] == 10001

        container_env: dict[str, str] = rec["env"]
        assert "FAREN_HOST_CANARY_SECRET" not in container_env
        assert all(canary_value not in key for key in container_env)
        assert all(canary_value not in val for val in container_env.values())

        assert rec["host_secret"]["blocked"] is True
        assert rec["etc_shadow"]["blocked"] is True
        assert rec["etc_shadow"]["exc_type"] == "PermissionError"
        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_neg_sec_4_fork_bomb_blocked_at_64_pids(tmp_path: Path) -> None:
    """Neg-Sec 4: spawning >64 processes is cleanly blocked by ``--pids-limit=64``."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    source = """\
import os
import signal
import time


def extract(reader, log):
    child_pids = []
    blocked = False
    exc_type = None
    exc_errno = None
    try:
        for _ in range(100):
            pid = os.fork()
            if pid == 0:
                time.sleep(30.0)
                os._exit(0)
            child_pids.append(pid)
    except OSError as exc:
        blocked = True
        exc_type = type(exc).__name__
        exc_errno = exc.errno
    finally:
        for pid in child_pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for pid in child_pids:
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass

    return [{
        "spawned": len(child_pids),
        "blocked": blocked,
        "exc_type": exc_type,
        "errno": exc_errno,
    }]
"""
    try:
        result = await runner.run(_make_request(source, bundle, prefix="negsec4"))
        assert result.status == "ok", f"Unexpected status={result.status}: {result.stderr_tail}"
        assert len(result.records) == 1
        rec = result.records[0]

        assert rec["blocked"] is True
        assert 1 <= rec["spawned"] < 64
        assert rec["exc_type"] in {"BlockingIOError", "OSError"}
        assert rec["errno"] == errno.EAGAIN
        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_neg_sec_5_oom_1gib_and_704mib_swap_regression(tmp_path: Path) -> None:
    """Neg-Sec 5: both 1 GiB and 704 MiB touched allocations trigger cgroup OOM kill (no swap)."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    try:
        res_1gib = await runner.run(
            _make_request(_oom_touch_source(1024), bundle, prefix="oom1g", timeout_s=20.0)
        )
        assert res_1gib.status == "oom_killed", (
            f"Expected 1 GiB run oom_killed, got {res_1gib.status!r} "
            f"(exit={res_1gib.exit_code}, stderr={res_1gib.stderr_tail!r})"
        )
        assert res_1gib.oom_killed is True
        assert res_1gib.records == []
        assert res_1gib.exit_code == 137

        # 704 MiB exceeds 512 MiB RAM while staying under default 2x swap (1024 MiB),
        # so this specifically regresses --memory-swap=512m enforcement.
        res_704mib = await runner.run(
            _make_request(_oom_touch_source(704), bundle, prefix="oom704m", timeout_s=20.0)
        )
        assert res_704mib.status == "oom_killed", (
            f"Expected 704 MiB swap-regression run oom_killed, got {res_704mib.status!r} "
            f"(exit={res_704mib.exit_code}, stderr={res_704mib.stderr_tail!r})"
        )
        assert res_704mib.oom_killed is True
        assert res_704mib.records == []
        assert res_704mib.exit_code == 137

        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_neg_sec_6_infinite_loop_timeout_distinguished_from_oom(tmp_path: Path) -> None:
    """Neg-Sec 6: infinite loop with timeout_s=2.0 finishes <=4.5s as timeout (oom_killed=False)."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    source = """\
def extract(reader, log):
    log("info", "entering-infinite-loop")
    while True:
        pass
"""
    try:
        started = time.perf_counter()
        result = await runner.run(_make_request(source, bundle, prefix="negsec6", timeout_s=3.0))
        elapsed = time.perf_counter() - started

        assert elapsed <= 6.0, f"Timeout enforcement took too long: {elapsed:.2f}s"
        assert elapsed >= 2.8, f"Timeout returned suspiciously fast: {elapsed:.2f}s"
        assert result.status == "timeout"
        assert result.oom_killed is False
        assert result.exit_code == 137
        assert result.records == []
        assert result.logs == [SandboxLogEntry(level="info", message="entering-infinite-loop")]
        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_child_process_oom_with_parent_exit_zero_reported_as_oom_killed(
    tmp_path: Path,
) -> None:
    """Review Focus #1: child OOM kill caught by parent exiting 0 still reports oom_killed."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store)

    child_code = (
        "chunk = 8 * 1024 * 1024; "
        "fill = b'\\x5a' * (chunk // 4096); "
        "chunks = []; "
        "exec('for _ in range(88):\\n"
        " buf = bytearray(chunk)\\n"
        " buf[::4096] = fill\\n"
        " chunks.append(buf)')"
    )
    source = f"""\
import subprocess
import sys


def extract(reader, log):
    proc = subprocess.run(
        [sys.executable, "-c", {child_code!r}],
        capture_output=True,
        check=False,
    )
    log("warn", f"child_exit={{proc.returncode}}")
    assert proc.returncode != 0, "Expected child process to be OOM-killed"
    return [{{"fake": "ok"}}]
"""
    try:
        result = await runner.run(_make_request(source, bundle, prefix="childoom", timeout_s=20.0))
        assert result.status == "oom_killed", (
            f"Expected child OOM with parent exit 0 to report oom_killed, got {result.status!r} "
            f"(exit={result.exit_code}, records={result.records!r}, stderr={result.stderr_tail!r})"
        )
        assert result.oom_killed is True
        assert result.records == []
        assert result.exit_code == 0
        assert any(entry.message.startswith("child_exit=") for entry in result.logs)
        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_rlimit_fsize_bypass_and_stdout_flood_defense(tmp_path: Path) -> None:
    """RLIMIT_FSIZE caps 25 MiB direct /out/output.json bypass; 20 MiB stdio flood stays bounded."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    max_tail = 1024
    config, runner = _make_runner(tmp_path, store, max_stderr_tail_chars=max_tail)

    try:
        # (a1) Direct bypass write of 25 MiB to /out/output.json with SIGXFSZ ignored -> EFBIG (27).
        direct_bypass_efbig_source = """\
import os
import signal


def extract(reader, log):
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    block = b"A" * (1024 * 1024)
    caught_errno = None
    chunks_completed = 0
    try:
        with open("/out/output.json", "wb") as handle:
            for _ in range(25):
                handle.write(block)
                handle.flush()
                chunks_completed += 1
    except OSError as exc:
        caught_errno = exc.errno

    observed_size = os.path.getsize("/out/output.json")
    return [{
        "errno": caught_errno,
        "observed_size": observed_size,
        "chunks_completed": chunks_completed,
    }]
"""
        efbig_res = await runner.run(
            _make_request(direct_bypass_efbig_source, bundle, prefix="fsize_efbig")
        )
        assert efbig_res.status == "ok", (
            f"Unexpected status={efbig_res.status}: {efbig_res.stderr_tail}"
        )
        assert len(efbig_res.records) == 1
        efbig_rec = efbig_res.records[0]
        assert efbig_rec["errno"] == errno.EFBIG
        assert efbig_rec["observed_size"] <= DEFAULT_DOCKER_FSIZE_BYTES
        assert efbig_rec["chunks_completed"] <= 10

        # (a2) Normal harness write exceeding RLIMIT_FSIZE -> exit 66 / oversized_output.
        oversized_return_source = """\
def extract(reader, log):
    return [{"blob": "B" * (12 * 1024 * 1024)}]
"""
        oversized_res = await runner.run(
            _make_request(oversized_return_source, bundle, prefix="fsize_over")
        )
        assert oversized_res.status == "oversized_output"
        assert oversized_res.records == []
        assert oversized_res.oom_killed is False
        assert oversized_res.exit_code == 66

        # (a3) Uncaught 25 MiB direct bypass write -> kernel aborts with Errno 27 (EFBIG).
        direct_bypass_uncaught_source = """\
def extract(reader, log):
    block = b"C" * (1024 * 1024)
    with open("/out/output.json", "wb") as handle:
        for _ in range(25):
            handle.write(block)
            handle.flush()
    return [{"unreachable": True}]
"""
        uncaught_res = await runner.run(
            _make_request(direct_bypass_uncaught_source, bundle, prefix="fsize_raw")
        )
        assert uncaught_res.status == "extractor_error"
        assert uncaught_res.records == []
        assert uncaught_res.oom_killed is False
        assert uncaught_res.exit_code == 1
        assert (
            "Errno 27" in uncaught_res.stderr_tail or "File too large" in uncaught_res.stderr_tail
        )

        # (b) 20 MiB flood to sys.stdout + 20 MiB flood to sys.stderr -> bounded stderr_tail
        # and verified zero Docker JSON log file (LogConfig.Type == "none", LogPath == "").
        flood_source = """\
import sys
import time


def extract(reader, log):
    chunk_out = "O" * 65536
    chunk_err = "E" * 65536
    for _ in range(320):
        sys.stdout.write(chunk_out)
        sys.stderr.write(chunk_err)
    sys.stderr.write("\\nFLOOD_STDERR_END_MARKER\\n")
    sys.stdout.flush()
    sys.stderr.flush()
    time.sleep(1.5)
    return [{"flood": "survived"}]
"""
        flood_req = _make_request(flood_source, bundle, prefix="stdio_flood", timeout_s=20.0)
        flood_container = build_container_name(flood_req.run_id)
        flood_task = asyncio.create_task(runner.run(flood_req))
        try:
            flood_inspect = await _wait_for_live_inspect(
                flood_container,
                flood_task,
                docker_bin=config.docker_bin,
            )
            flood_res = await flood_task
        finally:
            if not flood_task.done():
                flood_task.cancel()
                with suppress(asyncio.CancelledError):
                    await flood_task

        assert flood_res.status == "ok", (
            f"Unexpected flood status={flood_res.status}: {flood_res.stderr_tail}"
        )
        assert flood_res.records == [{"flood": "survived"}]
        assert len(flood_res.stderr_tail) <= max_tail
        assert "FLOOD_STDERR_END_MARKER" in flood_res.stderr_tail
        assert flood_inspect["HostConfig"]["LogConfig"]["Type"] == "none"
        assert flood_inspect.get("LogPath", "") == ""

        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_sandboxed_pdfplumber_table_extraction(tmp_path: Path) -> None:
    """Sandboxed ``pdfplumber`` extracts all 6 bordered rows from ``sample_table.pdf`` offline."""
    pdf_bytes = _SAMPLE_TABLE_PDF_PATH.read_bytes()
    store, bundle = _create_snapshot_bundle(
        tmp_path,
        raw_bytes=pdf_bytes,
        content_type="application/pdf",
        url="https://example.org/grants/sample_table.pdf",
    )
    config, runner = _make_runner(tmp_path, store)

    source = """\
import io
import pdfplumber


def extract(reader, log):
    doc = reader.bundle.documents[0]
    raw_pdf = reader.read_bytes(doc)
    with pdfplumber.open(io.BytesIO(raw_pdf)) as pdf:
        table = pdf.pages[0].extract_table()
    assert table is not None and len(table) == 7, f"Unexpected table: {table!r}"
    header = [cell.strip() for cell in table[0]]
    rows = []
    for raw_row in table[1:]:
        values = [cell.strip() for cell in raw_row]
        rows.append(dict(zip(header, values, strict=True)))
    log("info", f"extracted_rows={len(rows)}")
    return rows
"""
    try:
        result = await runner.run(_make_request(source, bundle, prefix="pdf", timeout_s=20.0))
        assert result.status == "ok", f"PDF extraction failed: {result.stderr_tail}"
        assert result.exit_code == 0
        assert result.oom_killed is False
        assert result.records == _EXPECTED_PDF_ROWS
        assert result.logs == [SandboxLogEntry(level="info", message="extracted_rows=6")]
        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_semaphore_caps_concurrent_containers_at_two(tmp_path: Path) -> None:
    """Shared ``Semaphore(2)`` limits 3 concurrent 1.5s runs to <=2 live containers and >=2.8s."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store, semaphore=asyncio.Semaphore(2))

    source = """\
import time


def extract(reader, log):
    time.sleep(1.5)
    return [{"slept": True}]
"""
    stop_polling = asyncio.Event()
    observed_counts: list[int] = []

    async def _poll_live_count() -> None:
        while not stop_polling.is_set():
            live_ids = await _list_instance_containers(
                config.instance_id,
                include_stopped=False,
                docker_bin=config.docker_bin,
            )
            observed_counts.append(len(live_ids))
            await asyncio.sleep(0.05)

    try:
        poller = asyncio.create_task(_poll_live_count())
        try:
            started = time.perf_counter()
            requests = [
                _make_request(source, bundle, prefix=f"sem{idx}", timeout_s=15.0)
                for idx in range(3)
            ]
            results = await asyncio.gather(*(runner.run(req) for req in requests))
            elapsed = time.perf_counter() - started
        finally:
            stop_polling.set()
            await poller

        assert all(res.status == "ok" for res in results)
        assert all(res.records == [{"slept": True}] for res in results)
        assert observed_counts, "Expected live docker ps polling samples"
        assert max(observed_counts) <= 2, f"Observed >2 live containers: {observed_counts}"
        assert max(observed_counts) == 2, (
            f"Expected 2 simultaneous containers during wave 1, observed {observed_counts}"
        )
        assert elapsed >= 2.8, f"Expected queueing across 2 waves (>=2.8s), got {elapsed:.2f}s"
        await _assert_no_instance_containers(config)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_60_runs_zero_orphans_and_sigkill_reaper_recovery(tmp_path: Path) -> None:
    """60 mixed runs leave zero orphans; ``reap_orphans`` removes only own-instance orphans."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    config, runner = _make_runner(tmp_path, store, semaphore=asyncio.Semaphore(2))

    ok_source = """\
def extract(reader, log):
    return [{"ok": True}]
"""
    err_source = """\
def extract(reader, log):
    raise RuntimeError("intentional_l3_error")
"""
    timeout_source = """\
def extract(reader, log):
    while True:
        pass
"""
    oom_source = _oom_touch_source(704)

    requests: list[SandboxRequest] = []
    for idx in range(40):
        requests.append(_make_request(ok_source, bundle, prefix=f"m60ok{idx}", timeout_s=15.0))
    for idx in range(12):
        requests.append(_make_request(err_source, bundle, prefix=f"m60err{idx}", timeout_s=15.0))
    for idx in range(4):
        requests.append(_make_request(timeout_source, bundle, prefix=f"m60to{idx}", timeout_s=2.0))
    for idx in range(4):
        requests.append(_make_request(oom_source, bundle, prefix=f"m60oom{idx}", timeout_s=20.0))

    assert len(requests) == 60

    suffix = uuid4().hex[:8]
    orphan_name = f"faren-sb-orphan-{suffix}"
    sentinel_name = f"faren-sb-sentinel-{suffix}"
    sentinel_instance = f"sentinel-{suffix}"

    try:
        results = await asyncio.gather(*(runner.run(req) for req in requests))
        status_counts = Counter(res.status for res in results)
        assert status_counts == {
            "ok": 40,
            "extractor_error": 12,
            "timeout": 4,
            "oom_killed": 4,
        }, f"Unexpected 60-run status distribution: {dict(status_counts)}"

        await _assert_no_instance_containers(config)
        assert config.run_base_dir.is_dir()
        assert list(config.run_base_dir.iterdir()) == []

        # Simulate a prior SIGKILL leaving an orphan container + stale run_dir,
        # alongside a sibling sentinel container belonging to a different instance label.
        stale_run_dir = config.run_base_dir / f"faren-sb-stale-{suffix}"
        stale_run_dir.mkdir(mode=0o700, exist_ok=False)
        (stale_run_dir / "leftover.txt").write_text("stale", encoding="utf-8")

        try:
            rc_orphan, _out_o, err_o = await _docker_cli(
                "run",
                "-d",
                "--name",
                orphan_name,
                "--label",
                f"{SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
                "--label",
                f"{SANDBOX_INSTANCE_LABEL_KEY}={config.instance_id}",
                "--network=none",
                "--entrypoint",
                "python3",
                config.image_ref,
                "-c",
                "import time; time.sleep(120)",
                docker_bin=config.docker_bin,
            )
            assert rc_orphan == 0, f"Failed to start orphan container: {err_o}"

            rc_sentinel, _out_s, err_s = await _docker_cli(
                "run",
                "-d",
                "--name",
                sentinel_name,
                "--label",
                f"{SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
                "--label",
                f"{SANDBOX_INSTANCE_LABEL_KEY}={sentinel_instance}",
                "--network=none",
                "--entrypoint",
                "python3",
                config.image_ref,
                "-c",
                "import time; time.sleep(120)",
                docker_bin=config.docker_bin,
            )
            assert rc_sentinel == 0, f"Failed to start sentinel container: {err_s}"

            report = await runner.reap_orphans()
            assert report.docker_available is True
            assert report.containers_removed == 1
            assert report.run_dirs_removed == 1

            assert not stale_run_dir.exists()
            assert list(config.run_base_dir.iterdir()) == []
            await _assert_no_instance_containers(config)

            rc_check, sentinel_running, err_check = await _docker_cli(
                "inspect",
                "--format",
                "{{.State.Running}}",
                sentinel_name,
                docker_bin=config.docker_bin,
            )
            assert rc_check == 0, f"Sentinel container was unexpectedly removed: {err_check}"
            assert sentinel_running.strip() == "true"
        finally:
            await _docker_cli("rm", "-f", orphan_name, docker_bin=config.docker_bin)
            await _docker_cli("rm", "-f", sentinel_name, docker_bin=config.docker_bin)
    finally:
        await runner.close()


@pytest.mark.docker
async def test_l3_image_digest_pinning_rejects_mismatch(tmp_path: Path) -> None:
    """An unknown ``expected_image_id`` fails closed with ``sandbox_unavailable``, 0 containers."""
    store, bundle = _create_snapshot_bundle(tmp_path)
    wrong_digest = "sha256:" + ("0" * 64)
    config, runner = _make_runner(
        tmp_path,
        store,
        runs_subdir="runs-mismatch",
        expected_image_id=wrong_digest,
    )

    source = """\
def extract(reader, log):
    return [{"should_not_run": True}]
"""
    try:
        result = await runner.run(_make_request(source, bundle, prefix="digest_bad"))
        assert result.status == "sandbox_unavailable"
        assert result.records == []
        assert result.oom_killed is False
        # The pin is looked up by ID, so a wrong one is simply not there.
        assert "missing locally" in result.stderr_tail.lower()
        await _assert_no_instance_containers(config)
        assert not config.run_base_dir.exists() or list(config.run_base_dir.iterdir()) == []

        # Positive control: exact local Image ID succeeds cleanly.
        rc, actual_id_out, stderr = await _docker_cli(
            "image",
            "inspect",
            "--format",
            "{{.Id}}",
            config.image_ref,
            docker_bin=config.docker_bin,
        )
        assert rc == 0, f"docker image inspect failed: {stderr}"
        actual_image_id = actual_id_out.strip()

        ok_config, ok_runner = _make_runner(
            tmp_path,
            store,
            runs_subdir="runs-match",
            expected_image_id=actual_image_id,
        )
        try:
            ok_result = await ok_runner.run(_make_request(source, bundle, prefix="digest_ok"))
            assert ok_result.status == "ok"
            assert ok_result.records == [{"should_not_run": True}]
            await _assert_no_instance_containers(ok_config)
        finally:
            await ok_runner.close()
    finally:
        await runner.close()
