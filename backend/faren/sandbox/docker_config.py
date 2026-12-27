"""Hardened Docker sandbox configuration and pure ADR-001 Amendment 1 argv builder."""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from faren.sandbox.image_builder import (
    DEFAULT_SANDBOX_IMAGE_REPO,
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    FAREN_SANDBOX_IMAGE_ENV,
    read_persisted_sandbox_image_id,
)

FAREN_DOCKER_BIN_ENV: str = "FAREN_DOCKER_BIN"
FAREN_SANDBOX_RLIMITS_ENV: str = "FAREN_SANDBOX_RLIMITS"
# RLIMIT_NPROC counts every process of the UID, so it has to leave room for the browser container.
RLIMIT_NPROC: int = 512
SANDBOX_LABEL_KEY: str = "faren.sandbox"
SANDBOX_LABEL_VALUE: str = "1"
SANDBOX_INSTANCE_LABEL_KEY: str = "faren.sandbox.instance"
CONTAINER_NAME_PREFIX: str = "faren-sb-"
CONTAINER_UID_GID: str = "10001:10001"
DEFAULT_SANDBOX_IMAGE_REF: str = f"{DEFAULT_SANDBOX_IMAGE_REPO}:latest"
DEFAULT_DOCKER_MEMORY: str = "512m"
DEFAULT_DOCKER_CPUS: str = "1"
DEFAULT_DOCKER_PIDS_LIMIT: int = 64
DEFAULT_DOCKER_FSIZE_BYTES: int = 10_485_760
DEFAULT_DOCKER_TMPFS_SIZE: str = "64m"
DEFAULT_STDIO_CAPTURE_BYTES: int = 65_536
DEFAULT_DOCKER_BIN: str = "docker"

_IMAGE_ID_FULLMATCH_PATTERN: str = r"sha256:[0-9a-f]{64}"
_RUN_ID_SEGMENT_PATTERN: str = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,118}"
_CONTAINER_NAME_PATTERN: str = rf"faren-sb-{_RUN_ID_SEGMENT_PATTERN}"
_INSTANCE_ID_PATTERN: str = r"[a-z0-9][a-z0-9._-]{0,63}"
_DOCKER_SIZE_PATTERN: str = r"[1-9][0-9]*[bkmgBKMG]?"
_DOCKER_TMPFS_SIZE_PATTERN: str = r"[1-9][0-9]*[kmgKMG]?"
_DOCKER_CPUS_PATTERN: str = r"[0-9]+(?:\.[0-9]+)?"


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_image_id(image_id: str) -> str:
    """Validate an immutable Docker Image ID (strictly ``^sha256:[0-9a-f]{64}$``)."""
    if (
        not isinstance(image_id, str)
        or re.fullmatch(_IMAGE_ID_FULLMATCH_PATTERN, image_id, re.ASCII) is None
    ):
        raise ValueError(
            f"Invalid Docker Image ID {image_id!r}; expected immutable sha256:<64 lowercase hex>"
        )
    return image_id


def compute_instance_label(run_base_dir: Path) -> str:
    """Compute a deterministic 12-char lowercase hex instance label from ``run_base_dir``."""
    if not isinstance(run_base_dir, Path):
        raise TypeError(f"run_base_dir must be a Path, got {type(run_base_dir).__name__}")
    raw_str = str(run_base_dir)
    if "\x00" in raw_str:
        raise ValueError("run_base_dir must not contain NUL bytes")
    canonical = str(run_base_dir.resolve())
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def build_container_name(run_id: str) -> str:
    """Build a validated ADR-001 container name ``faren-sb-<run_id>``."""
    if (
        not isinstance(run_id, str)
        or ".." in run_id
        or re.fullmatch(_RUN_ID_SEGMENT_PATTERN, run_id, re.ASCII) is None
    ):
        raise ValueError(
            f"Invalid run_id for Docker container name: {run_id!r}; "
            "expected ASCII [A-Za-z0-9][A-Za-z0-9_.-]{0,118} without '..'"
        )
    return f"{CONTAINER_NAME_PREFIX}{run_id}"


def validate_container_name(container_name: str) -> str:
    """Validate a FarenAI sandbox container name (``faren-sb-<run_id>``)."""
    if (
        not isinstance(container_name, str)
        or ".." in container_name
        or re.fullmatch(_CONTAINER_NAME_PATTERN, container_name, re.ASCII) is None
    ):
        raise ValueError(
            f"Invalid Docker container name {container_name!r}; "
            f"expected '{CONTAINER_NAME_PREFIX}<run_id>' with ASCII [A-Za-z0-9_.-] and no '..'"
        )
    return container_name


class DockerSandboxConfig(BaseModel):
    """Immutable configuration for ``DockerSandboxRunner`` (ADR-001 Amendment 1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    image_ref: str = DEFAULT_SANDBOX_IMAGE_REF
    expected_image_id: str | None = None
    run_base_dir: Path
    instance_id: str = ""
    memory: str = DEFAULT_DOCKER_MEMORY
    cpus: str = DEFAULT_DOCKER_CPUS
    pids_limit: int = Field(default=DEFAULT_DOCKER_PIDS_LIMIT, ge=1)
    fsize_bytes: int = Field(default=DEFAULT_DOCKER_FSIZE_BYTES, ge=1)
    tmpfs_size: str = DEFAULT_DOCKER_TMPFS_SIZE
    max_stdio_bytes: int = Field(default=DEFAULT_STDIO_CAPTURE_BYTES, ge=1)
    docker_bin: str = DEFAULT_DOCKER_BIN
    # A rootless engine without cgroups ignores --memory and --pids-limit. Process limits then
    # stand in for them: per process instead of per container, but enforced by the kernel.
    use_rlimits: bool = False

    @field_validator("run_base_dir", mode="before")
    @classmethod
    def _validate_run_base_dir_input(cls, value: Any) -> Any:
        if isinstance(value, str):
            if not value.strip():
                raise ValueError("run_base_dir must not be empty or whitespace-only")
            if "\x00" in value:
                raise ValueError("run_base_dir must not contain NUL bytes")
        elif isinstance(value, Path) and "\x00" in str(value):
            raise ValueError("run_base_dir must not contain NUL bytes")
        return value

    @field_validator("image_ref")
    @classmethod
    def _validate_image_ref(cls, value: str) -> str:
        if not value or value.strip() != value:
            raise ValueError("image_ref must be non-empty without surrounding whitespace")
        if value.startswith("-"):
            raise ValueError(f"image_ref must not start with '-': {value!r}")
        if any(ch.isspace() for ch in value) or _has_control_chars(value):
            raise ValueError(f"image_ref must not contain whitespace or control chars: {value!r}")
        return value

    @field_validator("expected_image_id")
    @classmethod
    def _validate_expected_image_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_image_id(value)

    @field_validator("memory")
    @classmethod
    def _validate_docker_memory(cls, value: str) -> str:
        if re.fullmatch(_DOCKER_SIZE_PATTERN, value, re.ASCII) is None:
            raise ValueError(
                f"Invalid Docker memory specification {value!r}; "
                "expected positive integer with optional unit [bkmgBKMG]"
            )
        return value

    @field_validator("tmpfs_size")
    @classmethod
    def _validate_tmpfs_size(cls, value: str) -> str:
        if re.fullmatch(_DOCKER_TMPFS_SIZE_PATTERN, value, re.ASCII) is None:
            raise ValueError(
                f"Invalid Docker tmpfs size specification {value!r}; "
                "expected positive integer with optional unit [kmgKMG]"
            )
        return value

    @field_validator("cpus")
    @classmethod
    def _validate_cpus(cls, value: str) -> str:
        if re.fullmatch(_DOCKER_CPUS_PATTERN, value, re.ASCII) is None:
            raise ValueError(f"Invalid Docker --cpus value {value!r}")
        parsed = float(value)
        if not math.isfinite(parsed) or parsed <= 0.0:
            raise ValueError(f"Docker --cpus value must be positive and finite: {value!r}")
        return value

    @field_validator("pids_limit", "fsize_bytes", "max_stdio_bytes", mode="before")
    @classmethod
    def _reject_bool_integers(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean value is not allowed for integer limit field")
        return value

    @field_validator("docker_bin")
    @classmethod
    def _validate_docker_bin(cls, value: str) -> str:
        if not value or value.strip() != value:
            raise ValueError("docker_bin must be non-empty without surrounding whitespace")
        if value.startswith("-"):
            raise ValueError(f"docker_bin must not start with '-': {value!r}")
        if _has_control_chars(value):
            raise ValueError(f"docker_bin must not contain control characters: {value!r}")
        return value

    @model_validator(mode="after")
    def _resolve_and_validate_instance_id(self) -> DockerSandboxConfig:
        if "instance_id" not in self.model_fields_set:
            object.__setattr__(self, "instance_id", compute_instance_label(self.run_base_dir))
            return self
        if re.fullmatch(_INSTANCE_ID_PATTERN, self.instance_id, re.ASCII) is None:
            raise ValueError(
                f"Invalid instance_id {self.instance_id!r}; "
                "expected lowercase ASCII [a-z0-9][a-z0-9._-]{0,63}"
            )
        return self

    @classmethod
    def from_env(
        cls,
        run_base_dir: Path,
        *,
        env: Mapping[str, str] | None = None,
        image_ref: str | None = None,
        expected_image_id: str | None = None,
        persisted_image_id_path: Path | None = None,
        docker_bin: str | None = None,
    ) -> DockerSandboxConfig:
        """Build a ``DockerSandboxConfig`` from environment overrides and persisted Image ID."""
        source_env: Mapping[str, str] = os.environ if env is None else env

        if image_ref is not None:
            resolved_image_ref = image_ref
        else:
            env_image = source_env.get(FAREN_SANDBOX_IMAGE_ENV, "").strip()
            resolved_image_ref = env_image or DEFAULT_SANDBOX_IMAGE_REF

        if expected_image_id is not None:
            resolved_expected_image_id: str | None = expected_image_id
        else:
            env_digest = source_env.get(FAREN_SANDBOX_IMAGE_DIGEST_ENV, "").strip()
            if env_digest:
                resolved_expected_image_id = env_digest
            elif persisted_image_id_path is not None:
                resolved_expected_image_id = read_persisted_sandbox_image_id(
                    persisted_image_id_path
                )
            else:
                resolved_expected_image_id = None

        if docker_bin is not None:
            resolved_docker_bin = docker_bin
        else:
            env_docker_bin = source_env.get(FAREN_DOCKER_BIN_ENV, "").strip()
            resolved_docker_bin = env_docker_bin or DEFAULT_DOCKER_BIN

        return cls(
            image_ref=resolved_image_ref,
            expected_image_id=resolved_expected_image_id,
            run_base_dir=run_base_dir,
            docker_bin=resolved_docker_bin,
            use_rlimits=source_env.get(FAREN_SANDBOX_RLIMITS_ENV, "").strip() == "1",
        )


def _docker_size_bytes(value: str) -> int:
    unit = value[-1].lower()
    if unit.isdigit():
        return int(value)
    return int(value[:-1]) * {"b": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[unit]


def _validate_run_dir_for_mount(run_dir: Path) -> Path:
    if not isinstance(run_dir, Path):
        raise TypeError(f"run_dir must be a Path, got {type(run_dir).__name__}")
    if not run_dir.is_absolute():
        raise ValueError(f"run_dir must be an absolute path: {run_dir!r}")
    if run_dir == run_dir.parent:
        raise ValueError(f"run_dir must not be filesystem root: {run_dir!r}")
    if ".." in run_dir.parts:
        raise ValueError(f"run_dir must not contain '..' path segments: {run_dir!r}")
    run_dir_str = str(run_dir)
    if ":" in run_dir_str or _has_control_chars(run_dir_str):
        raise ValueError(
            f"run_dir must not contain ':' or control characters for Docker -v mount: {run_dir!r}"
        )
    return run_dir


def build_docker_argv(
    *,
    container_name: str,
    verified_image_id: str,
    run_dir: Path,
    config: DockerSandboxConfig,
) -> list[str]:
    """Build the exact mandatory ``ADR-001 Amendment 1`` ``docker run`` argument vector.

    Pure function: never inspects the filesystem or invokes external processes.
    Never emits ``--rm`` (host inspects ``State.OOMKilled`` before ``docker rm -f``)
    and never mounts ``docker.sock``.
    """
    if not isinstance(config, DockerSandboxConfig):
        raise TypeError(f"config must be a DockerSandboxConfig, got {type(config).__name__}")

    validated_name = validate_container_name(container_name)
    validated_image_id = validate_image_id(verified_image_id)
    validated_run_dir = _validate_run_dir_for_mount(run_dir)

    if config.expected_image_id is not None and validated_image_id != config.expected_image_id:
        raise ValueError(
            f"verified_image_id {validated_image_id!r} does not match "
            f"config.expected_image_id {config.expected_image_id!r}"
        )

    rlimits: list[str] = []
    if config.use_rlimits:
        data_bytes = _docker_size_bytes(config.memory)
        rlimits = [
            "--ulimit",
            f"data={data_bytes}:{data_bytes}",
            "--ulimit",
            f"nproc={RLIMIT_NPROC}:{RLIMIT_NPROC}",
        ]

    return [
        config.docker_bin,
        "run",
        "--pull=never",
        "--name",
        validated_name,
        "--label",
        f"{SANDBOX_LABEL_KEY}={SANDBOX_LABEL_VALUE}",
        "--label",
        f"{SANDBOX_INSTANCE_LABEL_KEY}={config.instance_id}",
        "--log-driver=none",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        f"/tmp:rw,noexec,nosuid,size={config.tmpfs_size}",
        "--user",
        CONTAINER_UID_GID,
        f"--memory={config.memory}",
        f"--memory-swap={config.memory}",
        f"--cpus={config.cpus}",
        f"--pids-limit={config.pids_limit}",
        "--ulimit",
        f"fsize={config.fsize_bytes}:{config.fsize_bytes}",
        *rlimits,
        "-v",
        f"{validated_run_dir / 'in'}:/in:ro",
        "-v",
        f"{validated_run_dir / 'output.json'}:/out/output.json:rw",
        "-v",
        f"{validated_run_dir / 'logs.jsonl'}:/out/logs.jsonl:rw",
        validated_image_id,
    ]


__all__ = [
    "CONTAINER_NAME_PREFIX",
    "CONTAINER_UID_GID",
    "DEFAULT_DOCKER_BIN",
    "DEFAULT_DOCKER_CPUS",
    "DEFAULT_DOCKER_FSIZE_BYTES",
    "DEFAULT_DOCKER_MEMORY",
    "DEFAULT_DOCKER_PIDS_LIMIT",
    "DEFAULT_DOCKER_TMPFS_SIZE",
    "DEFAULT_SANDBOX_IMAGE_REF",
    "DEFAULT_STDIO_CAPTURE_BYTES",
    "FAREN_DOCKER_BIN_ENV",
    "FAREN_SANDBOX_RLIMITS_ENV",
    "SANDBOX_INSTANCE_LABEL_KEY",
    "SANDBOX_LABEL_KEY",
    "SANDBOX_LABEL_VALUE",
    "DockerSandboxConfig",
    "build_container_name",
    "build_docker_argv",
    "compute_instance_label",
    "validate_container_name",
    "validate_image_id",
]
