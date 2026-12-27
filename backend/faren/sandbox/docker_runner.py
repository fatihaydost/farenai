"""Hardened Docker SandboxRunner lifecycle implementation (ADR-001 Amendment 1).

Invokes the Docker CLI exclusively through ``asyncio.create_subprocess_exec`` (or an
injected test double), enforces bounded timeouts on every helper CLI call (``A-R3``),
bounds stdout/stderr pipe reads to ``config.max_stdio_bytes``, inspects
``{{json .State}}`` unconditionally after exit (including ``exit_code == 0`` for silent
cgroup v2 child OOM kills — Review Focus #1, ``A-R1``), and always cleans up containers
and staged run directories in ``finally:``.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxLogEntry,
    SandboxRequest,
    SandboxRunResult,
    SnapshotReader,
)
from faren.sandbox.docker_config import (
    CONTAINER_NAME_PREFIX,
    DEFAULT_STDIO_CAPTURE_BYTES,
    SANDBOX_INSTANCE_LABEL_KEY,
    SANDBOX_LABEL_KEY,
    SANDBOX_LABEL_VALUE,
    DockerSandboxConfig,
    build_container_name,
    build_docker_argv,
    validate_image_id,
)
from faren.sandbox.run_dir import (
    StagedRunDir,
    cleanup_run_dir,
    prepare_run_dir,
    read_sandbox_outputs,
)
from faren.sources.models import ExtractorCode, SnapshotBundle

DEFAULT_CLI_TIMEOUT_S: float = 10.0
DEFAULT_CREATE_RACE_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0, 1.5, 2.0)
DEFAULT_MAX_CONCURRENT_SANDBOXES: int = 2
DEFAULT_MAX_STDERR_TAIL_CHARS: int = 4_096

_STREAM_CHUNK_SIZE: int = 8_192
_EXIT_VALIDATION_ERROR: int = 65
_EXIT_OVERSIZED_OUTPUT: int = 66
_TIMEOUT_EXIT_CODE: int = 137
_UNAVAILABLE_EXIT_CODE: int = -1
_GRACEFUL_TERMINATE_MAX_S: float = 0.25
_REAP_MAX_S: float = 2.0

SnapshotReaderFactory = Callable[[SnapshotBundle], SnapshotReader]


class AsyncByteStream(Protocol):
    """Minimal async readable byte stream satisfied by ``asyncio.StreamReader``."""

    async def read(self, n: int = -1) -> bytes: ...


class SubprocessHandle(Protocol):
    """Minimal async subprocess interface satisfied by ``asyncio.subprocess.Process``."""

    @property
    def stdout(self) -> AsyncByteStream | None: ...

    @property
    def stderr(self) -> AsyncByteStream | None: ...

    @property
    def returncode(self) -> int | None: ...

    async def wait(self) -> int: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


class SubprocessExecFn(Protocol):
    """Async subprocess factory compatible with ``asyncio.create_subprocess_exec``."""

    async def __call__(
        self,
        program: str,
        *args: str,
        stdin: int | None = ...,
        stdout: int | None = ...,
        stderr: int | None = ...,
    ) -> SubprocessHandle: ...


@dataclass(frozen=True, slots=True)
class ReapReport:
    """Outcome summary returned by ``DockerSandboxRunner.reap_orphans``."""

    containers_removed: int
    run_dirs_removed: int
    docker_available: bool


@dataclass(frozen=True, slots=True)
class _CliCommandResult:
    """Outcome of a bounded auxiliary Docker CLI invocation."""

    ok: bool
    returncode: int
    stdout: str
    stderr: str
    error: str = ""
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class _DockerContainerOpResult:
    """Outcome of a bounded ``docker kill`` or ``docker rm -f`` CLI invocation."""

    daemon_ok: bool
    succeeded: bool
    no_such_container: bool


@dataclass(frozen=True, slots=True)
class _ContainerState:
    """Subset of Docker ``{{json .State}}`` fields used for A-R1 classification."""

    status: str
    exit_code: int
    oom_killed: bool
    error: str


def _truncate_tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def _validate_positive_timeout(value: float, field_name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0.0
    ):
        raise SandboxConfigurationError(f"{field_name} must be a positive finite number")
    return float(value)


def _validate_positive_int(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SandboxConfigurationError(f"{field_name} must be a positive integer")
    return value


def _validate_non_negative_delays(
    values: tuple[float, ...],
    field_name: str,
) -> tuple[float, ...]:
    if not isinstance(values, tuple):
        raise SandboxConfigurationError(
            f"{field_name} must be a tuple of non-negative finite numbers, "
            f"got {type(values).__name__}"
        )
    validated: list[float] = []
    for item in values:
        if (
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(float(item))
            or float(item) < 0.0
        ):
            raise SandboxConfigurationError(
                f"{field_name} entries must be non-negative finite numbers, got {item!r}"
            )
        validated.append(float(item))
    return tuple(validated)


def _is_no_such_container_text(stderr: str) -> bool:
    lower_stderr = stderr.lower()
    return "no such container" in lower_stderr or "not found" in lower_stderr


async def read_bounded_stream(
    stream: AsyncByteStream | None,
    max_bytes: int,
    *,
    chunk_size: int = _STREAM_CHUNK_SIZE,
    keep: Literal["head", "tail"] = "tail",
) -> bytes:
    """Drain an async byte stream to EOF while retaining at most ``max_bytes`` in memory.

    Excess bytes are read and immediately discarded so flooded child pipes neither
    deadlock the child process nor exhaust host memory.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError(f"max_bytes must be an integer >= 1, got {max_bytes!r}")
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError(f"chunk_size must be an integer >= 1, got {chunk_size!r}")
    if stream is None:
        return b""

    if keep == "head":
        buf = bytearray()
        while True:
            chunk = await stream.read(chunk_size)
            if not chunk:
                break
            remaining = max_bytes - len(buf)
            if remaining > 0:
                buf.extend(chunk[:remaining])
        return bytes(buf)

    chunks: deque[bytes] = deque()
    buffered = 0
    while True:
        chunk = await stream.read(chunk_size)
        if not chunk:
            break
        if len(chunk) >= max_bytes:
            chunks.clear()
            chunks.append(chunk[-max_bytes:])
            buffered = max_bytes
            continue
        chunks.append(chunk)
        buffered += len(chunk)
        while buffered > max_bytes:
            excess = buffered - max_bytes
            oldest = chunks[0]
            if len(oldest) <= excess:
                chunks.popleft()
                buffered -= len(oldest)
            else:
                chunks[0] = oldest[excess:]
                buffered -= excess
    return b"".join(chunks)


async def _collect_process_output(
    proc: SubprocessHandle,
    *,
    max_stdio_bytes: int,
    stdout_keep: Literal["head", "tail"] = "head",
    stderr_keep: Literal["head", "tail"] = "tail",
) -> tuple[int, bytes, bytes]:
    """Concurrently drain bounded stdout/stderr pipes and await process termination."""
    stdout_task = asyncio.create_task(
        read_bounded_stream(proc.stdout, max_bytes=max_stdio_bytes, keep=stdout_keep)
    )
    stderr_task = asyncio.create_task(
        read_bounded_stream(proc.stderr, max_bytes=max_stdio_bytes, keep=stderr_keep)
    )
    wait_task = asyncio.create_task(proc.wait())
    try:
        stdout_bytes, stderr_bytes, returncode = await asyncio.gather(
            stdout_task,
            stderr_task,
            wait_task,
        )
    except BaseException:
        for task in (stdout_task, stderr_task, wait_task):
            if not task.done():
                task.cancel()
        with suppress(BaseException):
            await asyncio.gather(stdout_task, stderr_task, wait_task, return_exceptions=True)
        raise

    final_rc = proc.returncode if proc.returncode is not None else returncode
    return final_rc, stdout_bytes, stderr_bytes


def _parse_container_state(raw_json: str) -> _ContainerState | None:
    """Parse Docker ``{{json .State}}`` payload strictly; return ``None`` if malformed."""
    cleaned = raw_json.strip()
    if not cleaned:
        return None
    try:
        parsed: Any = json.loads(cleaned)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(parsed, dict):
        return None

    status = parsed.get("Status")
    exit_code = parsed.get("ExitCode")
    oom_killed = parsed.get("OOMKilled")
    raw_error = parsed.get("Error", "")

    if not isinstance(status, str):
        return None
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        return None
    if not isinstance(oom_killed, bool):
        return None
    if raw_error is None:
        error = ""
    elif isinstance(raw_error, str):
        error = raw_error
    else:
        return None

    return _ContainerState(
        status=status,
        exit_code=exit_code,
        oom_killed=oom_killed,
        error=error,
    )


def _read_logs_safe(staged: StagedRunDir) -> list[SandboxLogEntry]:
    """Best-effort hardened read of staged ``logs.jsonl`` without loading ``output.json``."""
    try:
        parsed = read_sandbox_outputs(
            output_path=staged.output_path,
            logs_path=staged.logs_path,
            max_output_bytes=1,
            max_records=1,
        )
        return parsed.logs
    except Exception:
        return []


def _combine_error_details(*parts: str) -> str:
    non_empty = [part.strip() for part in parts if part and part.strip()]
    return "\n".join(non_empty)


class DockerSandboxRunner:
    """Hardened ``SandboxRunner`` executing ``ExtractorCode`` inside ``--network=none`` Docker."""

    def __init__(
        self,
        config: DockerSandboxConfig,
        reader_factory: SnapshotReaderFactory,
        *,
        semaphore: asyncio.Semaphore | None = None,
        cli_timeout_s: float = DEFAULT_CLI_TIMEOUT_S,
        max_stderr_tail_chars: int = DEFAULT_MAX_STDERR_TAIL_CHARS,
        create_race_retry_delays: tuple[float, ...] = DEFAULT_CREATE_RACE_RETRY_DELAYS,
        clock: Callable[[], float] | None = None,
        exec_fn: SubprocessExecFn | None = None,
    ) -> None:
        if not isinstance(config, DockerSandboxConfig):
            raise SandboxConfigurationError(
                f"config must be a DockerSandboxConfig, got {type(config).__name__}"
            )
        if not callable(reader_factory):
            raise SandboxConfigurationError("reader_factory must be callable")
        if semaphore is not None and not isinstance(semaphore, asyncio.Semaphore):
            raise SandboxConfigurationError(
                f"semaphore must be an asyncio.Semaphore or None, got {type(semaphore).__name__}"
            )
        validated_cli_timeout = _validate_positive_timeout(cli_timeout_s, "cli_timeout_s")
        validated_stderr_chars = _validate_positive_int(
            max_stderr_tail_chars, "max_stderr_tail_chars"
        )
        validated_retry_delays = _validate_non_negative_delays(
            create_race_retry_delays, "create_race_retry_delays"
        )
        if clock is not None and not callable(clock):
            raise SandboxConfigurationError("clock must be callable or None")
        if exec_fn is not None and not callable(exec_fn):
            raise SandboxConfigurationError("exec_fn must be callable or None")

        self._config = config
        self._reader_factory = reader_factory
        self._semaphore: asyncio.Semaphore = (
            semaphore
            if semaphore is not None
            else asyncio.Semaphore(DEFAULT_MAX_CONCURRENT_SANDBOXES)
        )
        self._cli_timeout_s = validated_cli_timeout
        self._max_stderr_tail_chars = validated_stderr_chars
        self._create_race_retry_delays = validated_retry_delays
        self._clock: Callable[[], float] = clock if clock is not None else time.perf_counter
        self._exec_fn: SubprocessExecFn = (
            exec_fn if exec_fn is not None else asyncio.create_subprocess_exec
        )
        self._active_containers: dict[str, Path] = {}
        self._background_cleanup_tasks: set[asyncio.Task[None]] = set()

    @property
    def config(self) -> DockerSandboxConfig:
        """Return the immutable ``DockerSandboxConfig`` bound to this runner."""
        return self._config

    async def _kill_and_reap_process(
        self,
        proc: SubprocessHandle,
        *,
        graceful_first: bool,
    ) -> None:
        """Terminate/kill and reap a subprocess within bounded wait budgets."""
        reap_budget = min(self._cli_timeout_s, _REAP_MAX_S)
        if proc.returncode is not None:
            return
        if graceful_first:
            with suppress(ProcessLookupError, OSError):
                proc.terminate()
            try:
                await asyncio.wait_for(
                    proc.wait(),
                    timeout=min(reap_budget, _GRACEFUL_TERMINATE_MAX_S),
                )
                return
            except (TimeoutError, OSError):
                pass
        if proc.returncode is None:
            with suppress(ProcessLookupError, OSError):
                proc.kill()
            with suppress(TimeoutError, OSError):
                await asyncio.wait_for(proc.wait(), timeout=reap_budget)

    async def _run_helper_cli(
        self,
        argv: list[str],
        *,
        label: str,
    ) -> _CliCommandResult:
        """Execute a bounded auxiliary Docker CLI command (never hangs past ``cli_timeout_s``)."""
        try:
            proc = await self._exec_fn(
                argv[0],
                *argv[1:],
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return _CliCommandResult(
                ok=False,
                returncode=_UNAVAILABLE_EXIT_CODE,
                stdout="",
                stderr="",
                error=f"Docker CLI binary {self._config.docker_bin!r} not found",
                timed_out=False,
            )
        except OSError as exc:
            return _CliCommandResult(
                ok=False,
                returncode=_UNAVAILABLE_EXIT_CODE,
                stdout="",
                stderr="",
                error=f"Failed to invoke Docker CLI while {label}: {exc}",
                timed_out=False,
            )

        helper_stdio_bytes = max(self._config.max_stdio_bytes, DEFAULT_STDIO_CAPTURE_BYTES)
        try:
            rc, stdout_bytes, stderr_bytes = await asyncio.wait_for(
                _collect_process_output(
                    proc,
                    max_stdio_bytes=helper_stdio_bytes,
                    stdout_keep="head",
                    stderr_keep="tail",
                ),
                timeout=self._cli_timeout_s,
            )
        except TimeoutError:
            await self._kill_and_reap_process(proc, graceful_first=False)
            return _CliCommandResult(
                ok=False,
                returncode=_UNAVAILABLE_EXIT_CODE,
                stdout="",
                stderr="",
                error=f"Docker CLI timed out after {self._cli_timeout_s}s while {label}",
                timed_out=True,
            )
        except BaseException:
            with suppress(ProcessLookupError, OSError):
                proc.kill()
            raise

        return _CliCommandResult(
            ok=True,
            returncode=rc,
            stdout=stdout_bytes.decode("utf-8", errors="replace"),
            stderr=stderr_bytes.decode("utf-8", errors="replace"),
            error="",
            timed_out=False,
        )

    async def _resolve_verified_image_id(self) -> tuple[str | None, str]:
        """Inspect local sandbox image ID and enforce optional ``expected_image_id`` pin.

        A pinned image is looked up by its immutable ID. The ``latest`` tag is shared by every
        install on the machine, so a build for another data directory may move it.
        """
        image_ref = self._config.expected_image_id or self._config.image_ref
        res = await self._run_helper_cli(
            [
                self._config.docker_bin,
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                image_ref,
            ],
            label=f"inspecting image {image_ref!r}",
        )
        if not res.ok:
            return None, res.error

        if res.returncode != 0:
            detail = _combine_error_details(res.stderr, res.stdout) or f"exit code {res.returncode}"
            lower_detail = detail.lower()
            if (
                "no such image" in lower_detail
                or "no such object" in lower_detail
                or "not found" in lower_detail
            ):
                return (
                    None,
                    f"Sandbox image {image_ref!r} is missing locally; "
                    f"run `uv run faren sandbox build` to build it ({detail})",
                )
            return (
                None,
                f"Docker sandbox unavailable while inspecting image {image_ref!r} "
                f"(ensure Docker daemon is running and run `uv run faren sandbox build`): {detail}",
            )

        raw_image_id = res.stdout.strip()
        try:
            verified_id = validate_image_id(raw_image_id)
        except ValueError:
            return (
                None,
                f"Docker image inspect returned invalid Image ID {raw_image_id!r} for "
                f"{self._config.image_ref!r} (expected immutable sha256:<64-hex>)",
            )

        if (
            self._config.expected_image_id is not None
            and verified_id != self._config.expected_image_id
        ):
            return (
                None,
                f"Sandbox image digest mismatch for {self._config.image_ref!r}: "
                f"expected {self._config.expected_image_id}, got {verified_id}; "
                "rebuild with `uv run faren sandbox build` or update FAREN_SANDBOX_IMAGE_DIGEST",
            )

        return verified_id, ""

    async def _bounded_docker_kill(self, container_name: str) -> _DockerContainerOpResult:
        """Issue bounded ``docker kill <name>`` and report daemon/NotFound status."""
        try:
            res = await self._run_helper_cli(
                [self._config.docker_bin, "kill", container_name],
                label=f"killing container {container_name!r}",
            )
        except Exception:
            return _DockerContainerOpResult(
                daemon_ok=False,
                succeeded=False,
                no_such_container=False,
            )
        if not res.ok:
            return _DockerContainerOpResult(
                daemon_ok=False,
                succeeded=False,
                no_such_container=False,
            )
        if res.returncode == 0:
            return _DockerContainerOpResult(
                daemon_ok=True,
                succeeded=True,
                no_such_container=False,
            )
        return _DockerContainerOpResult(
            daemon_ok=True,
            succeeded=False,
            no_such_container=_is_no_such_container_text(res.stderr),
        )

    async def _bounded_docker_rm(self, container_name: str) -> _DockerContainerOpResult:
        """Issue bounded ``docker rm -f <name>`` without ever raising or hanging.

        Detects missing containers across both Docker CLI < 25 (non-zero exit with
        ``no such container`` / ``not found`` on stderr) and Docker CLI >= 25 (exit 0
        with empty stdout when ``--force`` suppresses NotFound instead of echoing the
        removed container name).
        """
        try:
            res = await self._run_helper_cli(
                [self._config.docker_bin, "rm", "-f", container_name],
                label=f"removing container {container_name!r}",
            )
        except Exception:
            return _DockerContainerOpResult(
                daemon_ok=False,
                succeeded=False,
                no_such_container=False,
            )
        if not res.ok:
            return _DockerContainerOpResult(
                daemon_ok=False,
                succeeded=False,
                no_such_container=False,
            )
        if res.returncode == 0:
            if res.stdout.strip():
                return _DockerContainerOpResult(
                    daemon_ok=True,
                    succeeded=True,
                    no_such_container=False,
                )
            no_such = not res.stderr.strip() or _is_no_such_container_text(res.stderr)
            return _DockerContainerOpResult(
                daemon_ok=True,
                succeeded=False,
                no_such_container=no_such,
            )
        return _DockerContainerOpResult(
            daemon_ok=True,
            succeeded=False,
            no_such_container=_is_no_such_container_text(res.stderr),
        )

    async def _cleanup_container(
        self,
        container_name: str,
        proc: SubprocessHandle | None,
        *,
        may_have_pending_create: bool = False,
    ) -> None:
        """Reap any remaining client process and force-remove the container within bounds.

        When ``may_have_pending_create`` is ``True`` (e.g., timeout or cancellation fired
        while ``POST /containers/create`` was still in-flight inside ``dockerd``) and the
        immediate ``docker rm -f`` observes no container yet while the daemon is healthy,
        retries ``docker rm -f`` along ``create_race_retry_delays`` to reap late-created
        ``Status: created`` orphans and stops as soon as removal succeeds or the daemon fails.
        """
        with suppress(Exception):
            if proc is not None and proc.returncode is None:
                await self._kill_and_reap_process(proc, graceful_first=False)
        with suppress(Exception):
            rm_result = await self._bounded_docker_rm(container_name)
            if (
                not may_have_pending_create
                or not rm_result.daemon_ok
                or rm_result.succeeded
                or not rm_result.no_such_container
            ):
                return

            for delay_s in self._create_race_retry_delays:
                await asyncio.sleep(delay_s)
                rm_result = await self._bounded_docker_rm(container_name)
                if (
                    rm_result.succeeded
                    or not rm_result.daemon_ok
                    or not rm_result.no_such_container
                ):
                    return

    def _make_unavailable_result(
        self,
        *,
        start: float,
        message: str,
        exit_code: int = _UNAVAILABLE_EXIT_CODE,
    ) -> SandboxRunResult:
        duration_s = max(0.0, self._clock() - start)
        return SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            logs=[],
            exit_code=exit_code,
            oom_killed=False,
            duration_s=duration_s,
            stderr_tail=_truncate_tail(message, self._max_stderr_tail_chars),
        )

    async def _inspect_and_classify_exit(
        self,
        *,
        request: SandboxRequest,
        staged: StagedRunDir,
        container_name: str,
        run_rc: int,
        stdout_text: str,
        stderr_text: str,
        start: float,
    ) -> SandboxRunResult:
        """Inspect ``{{json .State}}`` unconditionally and classify container exit (A-R1)."""
        inspect_res = await self._run_helper_cli(
            [
                self._config.docker_bin,
                "inspect",
                "--format",
                "{{json .State}}",
                container_name,
            ],
            label=f"inspecting container state for {container_name!r}",
        )

        if not inspect_res.ok or inspect_res.returncode != 0:
            reason = (
                _combine_error_details(
                    inspect_res.error,
                    inspect_res.stderr,
                    stderr_text,
                    stdout_text,
                )
                or f"Failed to inspect container state for {container_name!r}"
            )
            return self._make_unavailable_result(
                start=start,
                message=reason,
                exit_code=run_rc if run_rc != 0 else _UNAVAILABLE_EXIT_CODE,
            )

        state = _parse_container_state(inspect_res.stdout)
        if state is None:
            reason = _combine_error_details(
                f"Docker inspect returned malformed container state for {container_name!r}",
                stderr_text,
            )
            return self._make_unavailable_result(
                start=start,
                message=reason,
                exit_code=run_rc if run_rc != 0 else _UNAVAILABLE_EXIT_CODE,
            )

        if state.status != "exited" or state.error.strip() != "":
            state_reason = (
                state.error.strip()
                if state.error.strip()
                else (
                    f"Container {container_name!r} did not exit cleanly (status={state.status!r})"
                )
            )
            reason = _combine_error_details(state_reason, stderr_text)
            unavailable_rc = (
                state.exit_code
                if state.exit_code != 0
                else (run_rc if run_rc != 0 else _UNAVAILABLE_EXIT_CODE)
            )
            return self._make_unavailable_result(
                start=start,
                message=reason,
                exit_code=unavailable_rc,
            )

        if state.oom_killed:
            captured_logs = await asyncio.to_thread(_read_logs_safe, staged)
            duration_s = max(0.0, self._clock() - start)
            oom_stderr = (
                stderr_text
                if stderr_text.strip()
                else "Container was OOM-killed by cgroup memory limit"
            )
            return SandboxRunResult(
                status="oom_killed",
                records=[],
                logs=captured_logs,
                exit_code=state.exit_code,
                oom_killed=True,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(oom_stderr, self._max_stderr_tail_chars),
            )

        if state.exit_code != 0:
            captured_logs = await asyncio.to_thread(_read_logs_safe, staged)
            duration_s = max(0.0, self._clock() - start)
            if state.exit_code == _EXIT_VALIDATION_ERROR:
                status: Literal["validation_error", "oversized_output", "extractor_error"] = (
                    "validation_error"
                )
                fallback_stderr = "Extractor output failed container validation (exit 65)"
            elif state.exit_code == _EXIT_OVERSIZED_OUTPUT:
                status = "oversized_output"
                fallback_stderr = "Sandbox output exceeded max_output_bytes (exit 66)"
            else:
                status = "extractor_error"
                fallback_stderr = f"Extractor exited with code {state.exit_code}"

            err_stderr = stderr_text if stderr_text.strip() else fallback_stderr
            return SandboxRunResult(
                status=status,
                records=[],
                logs=captured_logs,
                exit_code=state.exit_code,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(err_stderr, self._max_stderr_tail_chars),
            )

        parsed = await asyncio.to_thread(
            read_sandbox_outputs,
            output_path=staged.output_path,
            logs_path=staged.logs_path,
            max_output_bytes=request.max_output_bytes,
            max_records=request.max_records,
        )
        duration_s = max(0.0, self._clock() - start)

        if parsed.status != "ok":
            combined_err = _combine_error_details(stderr_text, parsed.error_detail)
            return SandboxRunResult(
                status=parsed.status,
                records=[],
                logs=parsed.logs,
                exit_code=0,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(combined_err, self._max_stderr_tail_chars),
            )

        return SandboxRunResult(
            status="ok",
            records=parsed.records,
            logs=parsed.logs,
            exit_code=0,
            oom_killed=False,
            duration_s=duration_s,
            stderr_tail=_truncate_tail(stderr_text, self._max_stderr_tail_chars),
        )

    async def _run_under_slot(
        self,
        request: SandboxRequest,
        *,
        extractor_source: str,
        container_name: str,
    ) -> SandboxRunResult:
        start = self._clock()

        verified_image_id, image_error = await self._resolve_verified_image_id()
        if verified_image_id is None:
            return self._make_unavailable_result(start=start, message=image_error)

        isolated_snapshot = request.snapshot.model_copy(deep=True)
        reader = self._reader_factory(isolated_snapshot)
        if not isinstance(reader, SnapshotReader):
            raise SandboxConfigurationError(
                f"reader_factory must return SnapshotReader, got {type(reader).__name__}"
            )

        prep_task = asyncio.create_task(
            asyncio.to_thread(
                prepare_run_dir,
                run_base_dir=self._config.run_base_dir,
                run_id=request.run_id,
                extractor_source=extractor_source,
                bundle=isolated_snapshot,
                reader=reader,
                max_records=request.max_records,
            )
        )
        try:
            staged = await asyncio.shield(prep_task)
        except BaseException:
            if prep_task.done():
                if not prep_task.cancelled():
                    late_staged: StagedRunDir | None = None
                    with suppress(BaseException):
                        late_staged = prep_task.result()
                    if late_staged is not None:
                        late_cleanup = asyncio.create_task(
                            asyncio.to_thread(cleanup_run_dir, late_staged.run_dir)
                        )
                        self._background_cleanup_tasks.add(late_cleanup)
                        late_cleanup.add_done_callback(self._background_cleanup_tasks.discard)
                        await asyncio.shield(late_cleanup)
            else:

                async def _cleanup_late_prep(task: asyncio.Task[StagedRunDir]) -> None:
                    try:
                        late_staged = await task
                    except BaseException:
                        return
                    with suppress(Exception):
                        await asyncio.to_thread(cleanup_run_dir, late_staged.run_dir)

                late_prep_cleanup = asyncio.create_task(_cleanup_late_prep(prep_task))
                self._background_cleanup_tasks.add(late_prep_cleanup)
                late_prep_cleanup.add_done_callback(self._background_cleanup_tasks.discard)
            raise

        container_launched = False
        may_have_pending_create = False
        run_proc: SubprocessHandle | None = None
        self._active_containers[container_name] = staged.run_dir

        try:
            run_argv = build_docker_argv(
                container_name=container_name,
                verified_image_id=verified_image_id,
                run_dir=staged.run_dir,
                config=self._config,
            )

            try:
                run_proc = await self._exec_fn(
                    run_argv[0],
                    *run_argv[1:],
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError:
                return self._make_unavailable_result(
                    start=start,
                    message=f"Docker CLI binary {self._config.docker_bin!r} not found",
                )
            except OSError as exc:
                return self._make_unavailable_result(
                    start=start,
                    message=f"Failed to launch Docker sandbox container: {exc}",
                )

            container_launched = True

            try:
                run_rc, stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    _collect_process_output(
                        run_proc,
                        max_stdio_bytes=self._config.max_stdio_bytes,
                        stdout_keep="head",
                        stderr_keep="tail",
                    ),
                    timeout=request.timeout_s,
                )
            except TimeoutError:
                may_have_pending_create = True
                kill_result = await self._bounded_docker_kill(container_name)
                may_have_pending_create = kill_result.no_such_container or not kill_result.daemon_ok
                await self._kill_and_reap_process(run_proc, graceful_first=True)
                captured_logs = await asyncio.to_thread(_read_logs_safe, staged)
                duration_s = max(0.0, self._clock() - start)
                return SandboxRunResult(
                    status="timeout",
                    records=[],
                    logs=captured_logs,
                    exit_code=_TIMEOUT_EXIT_CODE,
                    oom_killed=False,
                    duration_s=duration_s,
                    stderr_tail=_truncate_tail(
                        f"Sandbox execution timed out after {request.timeout_s}s",
                        self._max_stderr_tail_chars,
                    ),
                )
            except BaseException:
                may_have_pending_create = True
                with suppress(ProcessLookupError, OSError):
                    run_proc.kill()
                raise

            return await self._inspect_and_classify_exit(
                request=request,
                staged=staged,
                container_name=container_name,
                run_rc=run_rc,
                stdout_text=stdout_bytes.decode("utf-8", errors="replace"),
                stderr_text=stderr_bytes.decode("utf-8", errors="replace"),
                start=start,
            )
        finally:
            try:
                if container_launched:
                    retry_create_race = (
                        may_have_pending_create and container_name in self._active_containers
                    )
                    cleanup_task = asyncio.create_task(
                        self._cleanup_container(
                            container_name,
                            run_proc,
                            may_have_pending_create=retry_create_race,
                        )
                    )
                    self._background_cleanup_tasks.add(cleanup_task)
                    cleanup_task.add_done_callback(self._background_cleanup_tasks.discard)
                    await asyncio.shield(cleanup_task)
            finally:
                dir_cleanup_task = asyncio.create_task(
                    asyncio.to_thread(cleanup_run_dir, staged.run_dir)
                )
                self._background_cleanup_tasks.add(dir_cleanup_task)
                dir_cleanup_task.add_done_callback(self._background_cleanup_tasks.discard)
                try:
                    await asyncio.shield(dir_cleanup_task)
                finally:
                    self._active_containers.pop(container_name, None)

    def _sweep_stale_run_dirs(self, active_paths: tuple[Path, ...] | None = None) -> int:
        """Delete stale ``faren-sb-*`` directories under ``run_base_dir`` not currently active."""
        try:
            base_dir = self._config.run_base_dir.expanduser().resolve()
            if not base_dir.exists() or not base_dir.is_dir():
                return 0
            entries = list(base_dir.iterdir())
        except OSError:
            return 0

        active_dirs: set[Path] = set()
        snapshot_paths = (
            active_paths if active_paths is not None else tuple(self._active_containers.values())
        )
        for active_path in snapshot_paths:
            with suppress(OSError):
                active_dirs.add(active_path.resolve())

        removed = 0
        for entry in entries:
            if not entry.name.startswith(CONTAINER_NAME_PREFIX):
                continue
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
                resolved_entry = entry.resolve()
            except OSError:
                continue
            if resolved_entry.parent != base_dir or resolved_entry in active_dirs:
                continue
            cleanup_run_dir(entry)
            try:
                still_exists = entry.exists()
            except OSError:
                still_exists = True
            if not still_exists:
                removed += 1
        return removed

    async def reap_orphans(self) -> ReapReport:
        """Reap instance-scoped orphan Docker containers and stale ``faren-sb-*`` run dirs.

        Scoped strictly by ``label=faren.sandbox=1`` AND
        ``label=faren.sandbox.instance=<instance_id>`` so sibling instances or concurrent
        tests on the same host are never disturbed. Never raises when Docker is unavailable
        or stalls past ``cli_timeout_s`` (``A-R3``).
        """
        docker_available = False
        containers_removed = 0

        ps_res = await self._run_helper_cli(
            [
                self._config.docker_bin,
                "ps",
                "-aq",
                "--filter",
                f"label={SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
                "--filter",
                f"label={SANDBOX_INSTANCE_LABEL_KEY}={self._config.instance_id}",
            ],
            label=f"listing orphan containers for instance {self._config.instance_id!r}",
        )

        if ps_res.ok and ps_res.returncode == 0:
            docker_available = True
            raw_ids = [line.strip() for line in ps_res.stdout.splitlines() if line.strip()]
            candidate_ids = list(dict.fromkeys(raw_ids))
            for cid in candidate_ids:
                if (
                    cid in self._active_containers
                    or cid.startswith("-")
                    or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cid)
                ):
                    continue
                if self._active_containers:
                    name_res = await self._run_helper_cli(
                        [
                            self._config.docker_bin,
                            "inspect",
                            "--format",
                            "{{.Name}}",
                            cid,
                        ],
                        label=f"inspecting container name for {cid!r}",
                    )
                    if not name_res.ok:
                        docker_available = False
                        break
                    if name_res.returncode != 0:
                        continue
                    resolved_name = name_res.stdout.strip().lstrip("/")
                    if not resolved_name or resolved_name in self._active_containers:
                        continue
                rm_res = await self._run_helper_cli(
                    [self._config.docker_bin, "rm", "-f", cid],
                    label=f"reaping orphan container {cid!r}",
                )
                if not rm_res.ok:
                    docker_available = False
                    break
                if rm_res.returncode == 0:
                    containers_removed += 1

        active_paths_snapshot = tuple(self._active_containers.values())
        run_dirs_removed = await asyncio.to_thread(
            self._sweep_stale_run_dirs, active_paths_snapshot
        )
        return ReapReport(
            containers_removed=containers_removed,
            run_dirs_removed=run_dirs_removed,
            docker_available=docker_available,
        )

    async def _close_active_entry(self, container_name: str, run_dir: Path) -> None:
        try:
            await self._bounded_docker_rm(container_name)
        finally:
            await asyncio.to_thread(cleanup_run_dir, run_dir)

    async def close(self) -> None:
        """Force-remove all active containers, clean their run dirs, and drain pending cleanups."""
        active_snapshot = list(self._active_containers.items())
        for container_name, _ in active_snapshot:
            self._active_containers.pop(container_name, None)

        if active_snapshot:
            await asyncio.gather(
                *(
                    self._close_active_entry(container_name, run_dir)
                    for container_name, run_dir in active_snapshot
                ),
                return_exceptions=True,
            )

        pending_tasks = [task for task in self._background_cleanup_tasks if not task.done()]
        if pending_tasks:
            drain_budget = self._cli_timeout_s + min(self._cli_timeout_s, _REAP_MAX_S)
            done, still_pending = await asyncio.wait(pending_tasks, timeout=drain_budget)
            if done:
                await asyncio.gather(*done, return_exceptions=True)
            if still_pending:
                for task in still_pending:
                    task.cancel()
                with suppress(BaseException):
                    await asyncio.gather(*still_pending, return_exceptions=True)

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        """Execute an ``ExtractorCode`` request inside an isolated hardened Docker container."""
        if not isinstance(request.extractor, ExtractorCode):
            raise SandboxConfigurationError(
                "DockerSandboxRunner only supports ExtractorCode requests; "
                f"got {request.extractor.kind!r} (run_id={request.run_id!r})"
            )

        container_name = build_container_name(request.run_id)
        extractor_source = request.extractor.source

        async with self._semaphore:
            return await self._run_under_slot(
                request,
                extractor_source=extractor_source,
                container_name=container_name,
            )


__all__ = [
    "DEFAULT_CLI_TIMEOUT_S",
    "DEFAULT_CREATE_RACE_RETRY_DELAYS",
    "DEFAULT_MAX_CONCURRENT_SANDBOXES",
    "DEFAULT_MAX_STDERR_TAIL_CHARS",
    "AsyncByteStream",
    "DockerSandboxRunner",
    "ReapReport",
    "SnapshotReaderFactory",
    "SubprocessExecFn",
    "SubprocessHandle",
    "read_bounded_stream",
]
