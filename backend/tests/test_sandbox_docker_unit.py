"""L1 unit tests for DockerSandboxConfig, build_docker_argv, run_dir, and DockerSandboxRunner."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import sys
import time
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxLogEntry,
    SandboxRequest,
    SandboxRunner,
    SandboxStatus,
    SnapshotReader,
)
from faren.sandbox.docker_config import (
    CONTAINER_NAME_PREFIX,
    CONTAINER_UID_GID,
    DEFAULT_DOCKER_CPUS,
    DEFAULT_DOCKER_FSIZE_BYTES,
    DEFAULT_DOCKER_MEMORY,
    DEFAULT_DOCKER_PIDS_LIMIT,
    DEFAULT_STDIO_CAPTURE_BYTES,
    FAREN_DOCKER_BIN_ENV,
    SANDBOX_INSTANCE_LABEL_KEY,
    SANDBOX_LABEL_KEY,
    DockerSandboxConfig,
    build_container_name,
    build_docker_argv,
    compute_instance_label,
    validate_image_id,
)
from faren.sandbox.docker_runner import (
    DEFAULT_CLI_TIMEOUT_S,
    DEFAULT_CREATE_RACE_RETRY_DELAYS,
    DEFAULT_MAX_CONCURRENT_SANDBOXES,
    DockerSandboxRunner,
    ReapReport,
    read_bounded_stream,
)
from faren.sandbox.image_builder import (
    DEFAULT_SANDBOX_IMAGE_REPO,
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    FAREN_SANDBOX_IMAGE_ENV,
)
from faren.sandbox.run_dir import (
    DEFAULT_MAX_LOG_BYTES,
    DEFAULT_MAX_LOG_ENTRIES,
    IN_DIR_MODE,
    IN_FILE_MODE,
    MANIFEST_SCHEMA_VERSION,
    OUT_FILE_MODE,
    RUN_DIR_MODE,
    ParsedSandboxOutput,
    StagedRunDir,
    cleanup_run_dir,
    prepare_run_dir,
    read_sandbox_outputs,
)
from faren.sources.models import (
    BuiltinExtractorRef,
    CapturedXHR,
    ExtractorCode,
    SnapshotBundle,
    SnapshotDoc,
)

_VALID_IMAGE_ID = "sha256:" + "a" * 64
_OTHER_IMAGE_ID = "sha256:" + "b" * 64


def test_build_docker_argv_matches_adr001_flags_verbatim(tmp_path: Path) -> None:
    """build_docker_argv emits the exact ordered ADR-001 Amendment 1 flag set with no --rm."""
    run_base_dir = tmp_path / "sandbox-runs"
    run_dir = run_base_dir / "faren-sb-run_001"
    container_name = build_container_name("run_001")
    assert container_name == "faren-sb-run_001"

    config = DockerSandboxConfig(run_base_dir=run_base_dir)
    expected_instance_id = compute_instance_label(run_base_dir)
    assert config.instance_id == expected_instance_id
    assert config.image_ref == f"{DEFAULT_SANDBOX_IMAGE_REPO}:latest"
    assert config.expected_image_id is None
    assert config.memory == DEFAULT_DOCKER_MEMORY == "512m"
    assert config.cpus == DEFAULT_DOCKER_CPUS == "1"
    assert config.pids_limit == DEFAULT_DOCKER_PIDS_LIMIT == 64
    assert config.fsize_bytes == DEFAULT_DOCKER_FSIZE_BYTES == 10_485_760
    assert config.tmpfs_size == "64m"
    assert config.max_stdio_bytes == DEFAULT_STDIO_CAPTURE_BYTES == 65_536
    assert config.docker_bin == "docker"

    argv = build_docker_argv(
        container_name=container_name,
        verified_image_id=_VALID_IMAGE_ID,
        run_dir=run_dir,
        config=config,
    )

    assert argv == [
        "docker",
        "run",
        "--pull=never",
        "--name",
        "faren-sb-run_001",
        "--label",
        f"{SANDBOX_LABEL_KEY}=1",
        "--label",
        f"{SANDBOX_INSTANCE_LABEL_KEY}={expected_instance_id}",
        "--log-driver=none",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "--user",
        CONTAINER_UID_GID,
        "--memory=512m",
        "--memory-swap=512m",
        "--cpus=1",
        "--pids-limit=64",
        "--ulimit",
        "fsize=10485760:10485760",
        "-v",
        f"{run_dir / 'in'}:/in:ro",
        "-v",
        f"{run_dir / 'output.json'}:/out/output.json:rw",
        "-v",
        f"{run_dir / 'logs.jsonl'}:/out/logs.jsonl:rw",
        _VALID_IMAGE_ID,
    ]
    assert "--rm" not in argv
    assert all("docker.sock" not in token for token in argv)
    assert argv[-1] == _VALID_IMAGE_ID

    # Custom resource overrides keep --memory-swap locked to --memory and preserve flag order.
    custom_config = DockerSandboxConfig(
        image_ref="faren-sandbox:abc1234",
        expected_image_id=_VALID_IMAGE_ID,
        run_base_dir=run_base_dir,
        memory="256m",
        cpus="0.5",
        pids_limit=32,
        fsize_bytes=1_048_576,
        tmpfs_size="32m",
        max_stdio_bytes=16_384,
        docker_bin="/usr/local/bin/docker",
    )
    custom_argv = build_docker_argv(
        container_name="faren-sb-run_custom-2.0",
        verified_image_id=_VALID_IMAGE_ID,
        run_dir=run_dir,
        config=custom_config,
    )
    assert custom_argv[0] == "/usr/local/bin/docker"
    assert "--memory=256m" in custom_argv
    assert "--memory-swap=256m" in custom_argv
    assert "--cpus=0.5" in custom_argv
    assert "--pids-limit=32" in custom_argv
    assert "/tmp:rw,noexec,nosuid,size=32m" in custom_argv
    assert "fsize=1048576:1048576" in custom_argv
    assert "--rm" not in custom_argv
    assert custom_argv[-1] == _VALID_IMAGE_ID


def test_build_docker_argv_rejects_mutable_tag_or_invalid_container_name(tmp_path: Path) -> None:
    """Mutable image tags, malformed IDs, bad container names, and unsafe run_dirs raise."""
    run_base_dir = tmp_path / "runs"
    run_dir = run_base_dir / "faren-sb-run_1"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)

    invalid_image_ids: list[str] = [
        "faren-sandbox:latest",
        "faren-sandbox:dev",
        f"faren-sandbox@{_VALID_IMAGE_ID}",
        "",
        "   ",
        "sha256:",
        "sha256:" + "a" * 63,
        "sha256:" + "a" * 65,
        "sha256:" + "A" * 64,
        "sha256:" + "g" * 64,
        _VALID_IMAGE_ID + "\n",
        " " + _VALID_IMAGE_ID,
    ]
    for bad_id in invalid_image_ids:
        with pytest.raises(ValueError, match="Image ID"):
            validate_image_id(bad_id)
        with pytest.raises(ValueError, match="Image ID"):
            build_docker_argv(
                container_name="faren-sb-run_1",
                verified_image_id=bad_id,
                run_dir=run_dir,
                config=config,
            )

    assert validate_image_id(_VALID_IMAGE_ID) == _VALID_IMAGE_ID

    invalid_container_names: list[str] = [
        "",
        "   ",
        "--privileged",
        "evil-container",
        "run_1",
        "faren-sb-",
        "faren-sb--flag",
        "faren-sb-.hidden",
        "faren-sb-_leading",
        "faren-sb-bad name",
        "faren-sb-a/b",
        "faren-sb-a..b",
        "faren-sb-a:b",
        "faren-sb-run_1\n",
        "faren-sb-" + "a" * 120,
        "faren-sb-türkçe",
    ]
    for bad_name in invalid_container_names:
        with pytest.raises(ValueError, match="container"):
            build_docker_argv(
                container_name=bad_name,
                verified_image_id=_VALID_IMAGE_ID,
                run_dir=run_dir,
                config=config,
            )

    for bad_run_id in ("", "   ", "-flag", "bad name", "../escape", "a..b", "a/b", "a" * 120):
        with pytest.raises(ValueError, match="run_id"):
            build_container_name(bad_run_id)

    # Relative run_dir, filesystem root, traversal, or colon (Docker -v delimiter) must fail.
    for bad_run_dir in (
        Path("relative/run_1"),
        Path("/"),
        tmp_path / ".." / "escape",
        tmp_path / "dir:with:colon",
    ):
        with pytest.raises(ValueError, match="run_dir"):
            build_docker_argv(
                container_name="faren-sb-run_1",
                verified_image_id=_VALID_IMAGE_ID,
                run_dir=bad_run_dir,
                config=config,
            )

    # Defense-in-depth: verified_image_id must match config.expected_image_id when pinned.
    pinned_config = DockerSandboxConfig(
        run_base_dir=run_base_dir,
        expected_image_id=_VALID_IMAGE_ID,
    )
    with pytest.raises(ValueError, match="expected_image_id"):
        build_docker_argv(
            container_name="faren-sb-run_1",
            verified_image_id=_OTHER_IMAGE_ID,
            run_dir=run_dir,
            config=pinned_config,
        )


def test_compute_instance_label_is_deterministic_and_distinct_per_base_dir(tmp_path: Path) -> None:
    """Two distinct base directories produce distinct, deterministic 12-char lowercase hex IDs."""
    dir_a = tmp_path / "instance-a"
    dir_b = tmp_path / "instance-b"
    dir_a.mkdir()
    symlink_a = tmp_path / "instance-a-link"
    symlink_a.symlink_to(dir_a)

    label_a = compute_instance_label(dir_a)
    label_a_again = compute_instance_label(dir_a / ".")
    label_a_symlink = compute_instance_label(symlink_a)
    label_b = compute_instance_label(dir_b)

    assert re.fullmatch(r"[0-9a-f]{12}", label_a)
    assert re.fullmatch(r"[0-9a-f]{12}", label_b)
    expected_a = hashlib.sha256(str(dir_a.resolve()).encode("utf-8")).hexdigest()[:12]
    assert label_a == expected_a
    assert label_a == label_a_again
    assert label_a == label_a_symlink
    assert label_a != label_b


def test_docker_sandbox_config_immutability_validation_and_from_env(tmp_path: Path) -> None:
    """DockerSandboxConfig is frozen, forbids extras, validates bounds, and honors env vars."""
    assert FAREN_DOCKER_BIN_ENV == "FAREN_DOCKER_BIN"
    assert SANDBOX_LABEL_KEY == "faren.sandbox"
    assert SANDBOX_INSTANCE_LABEL_KEY == "faren.sandbox.instance"
    assert CONTAINER_UID_GID == "10001:10001"
    assert DEFAULT_DOCKER_MEMORY == "512m"
    assert DEFAULT_DOCKER_CPUS == "1"
    assert DEFAULT_DOCKER_PIDS_LIMIT == 64
    assert DEFAULT_DOCKER_FSIZE_BYTES == 10_485_760
    assert DEFAULT_STDIO_CAPTURE_BYTES == 65_536

    run_base_dir = tmp_path / "runs"
    cfg = DockerSandboxConfig(run_base_dir=run_base_dir)

    # Frozen model rejects mutation; extra="forbid" rejects unknown keys.
    with pytest.raises(ValidationError):
        cfg.memory = "1g"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        DockerSandboxConfig(run_base_dir=run_base_dir, unknown_field="nope")  # type: ignore[call-arg]

    # Round-trip serialization preserves derived instance_id cleanly.
    round_tripped = DockerSandboxConfig.model_validate(cfg.model_dump())
    assert round_tripped == cfg

    # from_env reads FAREN_SANDBOX_IMAGE, FAREN_SANDBOX_IMAGE_DIGEST, and FAREN_DOCKER_BIN.
    from_env_cfg = DockerSandboxConfig.from_env(
        run_base_dir,
        env={
            FAREN_SANDBOX_IMAGE_ENV: " faren-sandbox:deadbeef ",
            FAREN_SANDBOX_IMAGE_DIGEST_ENV: f" {_VALID_IMAGE_ID} ",
            FAREN_DOCKER_BIN_ENV: " /custom/bin/docker ",
        },
    )
    assert from_env_cfg.image_ref == "faren-sandbox:deadbeef"
    assert from_env_cfg.expected_image_id == _VALID_IMAGE_ID
    assert from_env_cfg.docker_bin == "/custom/bin/docker"
    assert from_env_cfg.instance_id == compute_instance_label(run_base_dir)

    # Blank/absent env vars fall back to safe defaults; explicit kwargs override env.
    default_env_cfg = DockerSandboxConfig.from_env(
        run_base_dir,
        env={
            FAREN_SANDBOX_IMAGE_ENV: "   ",
            FAREN_SANDBOX_IMAGE_DIGEST_ENV: "",
            FAREN_DOCKER_BIN_ENV: "",
        },
    )
    assert default_env_cfg.image_ref == f"{DEFAULT_SANDBOX_IMAGE_REPO}:latest"
    assert default_env_cfg.expected_image_id is None
    assert default_env_cfg.docker_bin == "docker"

    override_env_cfg = DockerSandboxConfig.from_env(
        run_base_dir,
        env={
            FAREN_SANDBOX_IMAGE_ENV: "faren-sandbox:from-env",
            FAREN_SANDBOX_IMAGE_DIGEST_ENV: _VALID_IMAGE_ID,
            FAREN_DOCKER_BIN_ENV: "/from-env/docker",
        },
        image_ref="faren-sandbox:override",
        expected_image_id=_OTHER_IMAGE_ID,
        docker_bin="/override/docker",
    )
    assert override_env_cfg.image_ref == "faren-sandbox:override"
    assert override_env_cfg.expected_image_id == _OTHER_IMAGE_ID
    assert override_env_cfg.docker_bin == "/override/docker"

    # Invalid digest in env fails fast with ValidationError.
    with pytest.raises(ValidationError):
        DockerSandboxConfig.from_env(
            run_base_dir,
            env={FAREN_SANDBOX_IMAGE_DIGEST_ENV: "faren-sandbox:latest"},
        )

    # Rejects dangerous / invalid config fields that flow into docker CLI arguments.
    invalid_kwargs_cases: list[dict[str, Any]] = [
        {"expected_image_id": "faren-sandbox:latest"},
        {"memory": "0m"},
        {"memory": "-512m"},
        {"memory": "512m --privileged"},
        {"cpus": "0"},
        {"cpus": "0.0"},
        {"cpus": "-1"},
        {"cpus": "nan"},
        {"cpus": "1 --privileged"},
        {"tmpfs_size": "64m,exec"},
        {"tmpfs_size": "64b"},
        {"tmpfs_size": "0m"},
        {"pids_limit": 0},
        {"pids_limit": True},
        {"fsize_bytes": 0},
        {"fsize_bytes": True},
        {"max_stdio_bytes": 0},
        {"max_stdio_bytes": True},
        {"image_ref": ""},
        {"image_ref": "-evil"},
        {"image_ref": "bad image"},
        {"docker_bin": ""},
        {"docker_bin": "   "},
        {"docker_bin": "-evil"},
        {"docker_bin": "docker\n"},
        {"instance_id": ""},
        {"instance_id": "bad label"},
        {"instance_id": "a=b"},
        {"instance_id": "--flag"},
        {"run_base_dir": ""},
        {"run_base_dir": "   "},
    ]
    for invalid_kwargs in invalid_kwargs_cases:
        params: dict[str, Any] = {"run_base_dir": run_base_dir, **invalid_kwargs}
        with pytest.raises(ValidationError):
            DockerSandboxConfig(**params)


def _make_nested_bundle_and_reader() -> tuple[SnapshotBundle, SnapshotReader, bytes, bytes]:
    html_bytes = "<h1>Burslar</h1><p>Merhaba Dünya</p>".encode()
    xhr_bytes = json.dumps({"items": [{"id": "xhr-1", "title": "Merit Grant"}]}).encode("utf-8")
    xhr = CapturedXHR(
        url="https://example.org/api/v1/items.json",
        method="POST",
        status_code=200,
        content_type="application/json; charset=utf-8",
        body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
        raw_bytes_path="xhr/api/v1/items.json",
    )
    doc = SnapshotDoc(
        url="https://example.org/announcements/2026",
        content_type="text/html; charset=utf-8",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="pages/2026/doc_000.html",
        captured_xhr=[xhr],
    )
    bundle = SnapshotBundle(
        bundle_id="bnd_stage_001",
        source_id="src_stage_001",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[doc],
    )
    reader = SnapshotReader.from_mapping(
        bundle,
        {
            "pages/2026/doc_000.html": html_bytes,
            "xhr/api/v1/items.json": xhr_bytes,
        },
    )
    return bundle, reader, html_bytes, xhr_bytes


def test_prepare_run_dir_sets_adr001_r2_permissions_and_writes_manifest(tmp_path: Path) -> None:
    """prepare_run_dir sets ADR-001 R2 modes despite strict umask and writes spec §3.2 manifest."""
    assert MANIFEST_SCHEMA_VERSION == 1
    assert RUN_DIR_MODE == 0o700
    assert IN_DIR_MODE == 0o755
    assert IN_FILE_MODE == 0o644
    assert OUT_FILE_MODE == 0o666

    bundle, reader, html_bytes, xhr_bytes = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    extractor_source = (
        "def extract(reader, log):\n"
        '    log("info", "ok")\n'
        '    return [{"url": reader.bundle.documents[0].url}]\n'
    )

    # Set the strictest possible process umask (0o077) to prove explicit os.chmod is applied
    # to every created directory and file so UID 10001 access never depends on host umask.
    previous_umask = os.umask(0o077)
    try:
        staged = prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_stage_001",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=reader,
            max_records=250,
        )
    finally:
        os.umask(previous_umask)

    try:
        assert isinstance(staged, StagedRunDir)
        assert staged.run_dir.parent == run_base_dir.resolve()
        assert staged.run_dir.name.startswith(f"{CONTAINER_NAME_PREFIX}run_stage_001")
        assert staged.in_dir == staged.run_dir / "in"
        assert staged.files_dir == staged.in_dir / "files"
        assert staged.manifest_path == staged.in_dir / "manifest.json"
        assert staged.extractor_path == staged.in_dir / "extractor.py"
        assert staged.output_path == staged.run_dir / "output.json"
        assert staged.logs_path == staged.run_dir / "logs.jsonl"

        with pytest.raises(FrozenInstanceError):
            staged.run_dir = tmp_path  # type: ignore[misc]

        # ADR-001 R2 permissions on run_dir, /in tree, snapshot files, and pre-created /out files.
        staged_doc_path = staged.files_dir / "pages" / "2026" / "doc_000.html"
        staged_xhr_path = staged.files_dir / "xhr" / "api" / "v1" / "items.json"

        assert stat.S_IMODE(staged.run_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(staged.in_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE(staged.files_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "pages").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "pages" / "2026").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "xhr").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "xhr" / "api").stat().st_mode) == 0o755
        assert stat.S_IMODE((staged.files_dir / "xhr" / "api" / "v1").stat().st_mode) == 0o755

        assert stat.S_IMODE(staged.manifest_path.stat().st_mode) == 0o644
        assert stat.S_IMODE(staged.extractor_path.stat().st_mode) == 0o644
        assert stat.S_IMODE(staged_doc_path.stat().st_mode) == 0o644
        assert stat.S_IMODE(staged_xhr_path.stat().st_mode) == 0o644

        assert stat.S_IMODE(staged.output_path.stat().st_mode) == 0o666
        assert stat.S_IMODE(staged.logs_path.stat().st_mode) == 0o666
        assert staged.output_path.read_bytes() == b""
        assert staged.logs_path.read_bytes() == b""

        # Staged file payloads match verbatim.
        assert staged.extractor_path.read_text(encoding="utf-8") == extractor_source
        assert staged_doc_path.read_bytes() == html_bytes
        assert staged_xhr_path.read_bytes() == xhr_bytes

        # manifest.json matches spec §3.2 and container harness schema verbatim.
        manifest = json.loads(staged.manifest_path.read_text(encoding="utf-8"))
        assert manifest == {
            "schema_version": 1,
            "bundle_id": "bnd_stage_001",
            "source_id": "src_stage_001",
            "fetched_at": "2026-12-09T22:00:00.000000Z",
            "documents": [
                {
                    "url": "https://example.org/announcements/2026",
                    "content_type": "text/html; charset=utf-8",
                    "status_code": 200,
                    "sha256": hashlib.sha256(html_bytes).hexdigest(),
                    "raw_bytes_path": "pages/2026/doc_000.html",
                    "captured_xhr": [
                        {
                            "url": "https://example.org/api/v1/items.json",
                            "method": "POST",
                            "status_code": 200,
                            "content_type": "application/json; charset=utf-8",
                            "body_sha256": hashlib.sha256(xhr_bytes).hexdigest(),
                            "raw_bytes_path": "xhr/api/v1/items.json",
                        }
                    ],
                }
            ],
            "max_records": 250,
        }

        # Staged run_dir integrates directly with build_docker_argv mount validation.
        config = DockerSandboxConfig(run_base_dir=run_base_dir)
        argv = build_docker_argv(
            container_name=build_container_name("run_stage_001"),
            verified_image_id=_VALID_IMAGE_ID,
            run_dir=staged.run_dir,
            config=config,
        )
        assert f"{staged.in_dir}:/in:ro" in argv
        assert f"{staged.output_path}:/out/output.json:rw" in argv
        assert f"{staged.logs_path}:/out/logs.jsonl:rw" in argv
    finally:
        cleanup_run_dir(staged.run_dir)

    assert not staged.run_dir.exists()
    # Second cleanup call on already-removed path is an idempotent best-effort no-op.
    cleanup_run_dir(staged.run_dir)


def test_prepare_run_dir_cleans_up_on_staging_failure_and_validates_inputs(tmp_path: Path) -> None:
    """Staging failures clean up partial run_dirs; bad paths, inputs, and symlinks are blocked."""
    bundle, reader, html_bytes, xhr_bytes = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    extractor_source = "def extract(reader, log):\n    return []\n"

    # 1. Missing snapshot bytes during copy (after first doc already staged) cleans up run_dir.
    incomplete_reader = SnapshotReader.from_mapping(
        bundle,
        {"pages/2026/doc_000.html": html_bytes},
    )
    with pytest.raises(FileNotFoundError):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_missing_xhr",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=incomplete_reader,
            max_records=100,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 2. Traversal raw_bytes_path (via model_construct) is rejected and cleaned up.
    escape_marker = tmp_path / "escaped.txt"
    for bad_rel_path in ("../escaped.txt", "/etc/passwd", "nested\\evil.bin", "a/../b.bin"):
        bad_doc = SnapshotDoc.model_construct(
            url="https://example.org/evil",
            content_type="text/html",
            status_code=200,
            sha256="a" * 64,
            raw_bytes_path=bad_rel_path,
            captured_xhr=[],
        )
        bad_bundle = SnapshotBundle.model_construct(
            bundle_id="bnd_evil",
            source_id="src_evil",
            fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
            documents=[bad_doc],
        )
        raw_reader = SnapshotReader(bundle=bundle, bytes_loader=lambda _p: b"data")
        object.__setattr__(raw_reader, "_bundle", bad_bundle)
        with pytest.raises(ValueError, match="raw_bytes_path"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id="run_bad_path",
                extractor_source=extractor_source,
                bundle=bad_bundle,
                reader=raw_reader,
                max_records=100,
            )
    assert not escape_marker.exists()
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 3. Conflicting file vs directory path in bundle fails cleanly and removes partial run_dir.
    conflict_xhr = CapturedXHR(
        url="https://example.org/api/conflict.json",
        method="GET",
        status_code=200,
        content_type="application/json",
        body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
        raw_bytes_path="shared/node/child.json",
    )
    conflict_doc = SnapshotDoc(
        url="https://example.org/conflict",
        content_type="text/html",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/node",
        captured_xhr=[conflict_xhr],
    )
    conflict_bundle = SnapshotBundle(
        bundle_id="bnd_conflict",
        source_id="src_conflict",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[conflict_doc],
    )
    conflict_reader = SnapshotReader.from_mapping(
        conflict_bundle,
        {"shared/node": html_bytes, "shared/node/child.json": xhr_bytes},
    )
    with pytest.raises(ValueError, match="conflicts"):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_conflict",
            extractor_source=extractor_source,
            bundle=conflict_bundle,
            reader=conflict_reader,
            max_records=100,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Reverse conflict (directory created first, then file targeting same path) also fails cleanly.
    rev_xhr = CapturedXHR(
        url="https://example.org/api/rev-conflict.json",
        method="GET",
        status_code=200,
        content_type="application/json",
        body_sha256=hashlib.sha256(xhr_bytes).hexdigest(),
        raw_bytes_path="shared/node",
    )
    rev_doc = SnapshotDoc(
        url="https://example.org/rev-conflict",
        content_type="text/html",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/node/child.html",
        captured_xhr=[rev_xhr],
    )
    rev_bundle = SnapshotBundle(
        bundle_id="bnd_rev_conflict",
        source_id="src_rev_conflict",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[rev_doc],
    )
    rev_reader = SnapshotReader.from_mapping(
        rev_bundle,
        {"shared/node/child.html": html_bytes, "shared/node": xhr_bytes},
    )
    with pytest.raises(ValueError, match="conflicts"):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_rev_conflict",
            extractor_source=extractor_source,
            bundle=rev_bundle,
            reader=rev_reader,
            max_records=100,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 4. Invalid run_id, extractor_source, max_records, mismatched reader, or bad run_base_dir.
    for bad_run_id in ("", "   ", "-flag", "../escape", "a/b", "a..b", "bad:id"):
        with pytest.raises(ValueError, match="run_id"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id=bad_run_id,
                extractor_source=extractor_source,
                bundle=bundle,
                reader=reader,
                max_records=10,
            )

    for bad_source in ("", "   ", "def extract(r, l):\n    return []\x00"):
        with pytest.raises(ValueError, match="extractor_source"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id="run_bad_src",
                extractor_source=bad_source,
                bundle=bundle,
                reader=reader,
                max_records=10,
            )

    for bad_max_records in (0, -5, True):
        with pytest.raises(ValueError, match="max_records"):
            prepare_run_dir(
                run_base_dir=run_base_dir,
                run_id="run_bad_max",
                extractor_source=extractor_source,
                bundle=bundle,
                reader=reader,
                max_records=bad_max_records,
            )

    other_bundle = bundle.model_copy(update={"bundle_id": "bnd_other"})
    other_reader = SnapshotReader.from_mapping(
        other_bundle,
        {
            "pages/2026/doc_000.html": html_bytes,
            "xhr/api/v1/items.json": xhr_bytes,
        },
    )
    with pytest.raises(ValueError, match="reader"):
        prepare_run_dir(
            run_base_dir=run_base_dir,
            run_id="run_mismatch",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=other_reader,
            max_records=10,
        )

    with pytest.raises(ValueError, match="run_base_dir"):
        prepare_run_dir(
            run_base_dir=tmp_path / "dir:with:colon",
            run_id="run_bad_base",
            extractor_source=extractor_source,
            bundle=bundle,
            reader=reader,
            max_records=10,
        )
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 5. Two calls with the same run_id allocate distinct unique faren-sb-* folders without clobber.
    staged_a = prepare_run_dir(
        run_base_dir=run_base_dir,
        run_id="run_dup",
        extractor_source=extractor_source,
        bundle=bundle,
        reader=reader,
        max_records=10,
    )
    staged_b = prepare_run_dir(
        run_base_dir=run_base_dir,
        run_id="run_dup",
        extractor_source=extractor_source,
        bundle=bundle,
        reader=reader,
        max_records=10,
    )
    try:
        assert staged_a.run_dir != staged_b.run_dir
        assert staged_a.run_dir.name.startswith("faren-sb-run_dup")
        assert staged_b.run_dir.name.startswith("faren-sb-run_dup")
        assert staged_a.manifest_path.is_file()
        assert staged_b.manifest_path.is_file()
    finally:
        cleanup_run_dir(staged_a.run_dir)
        cleanup_run_dir(staged_b.run_dir)

    # 6. Deduplicated shared raw_bytes_path across doc and captured_xhr stages cleanly.
    shared_xhr = CapturedXHR(
        url="https://example.org/api/shared.bin",
        method="GET",
        status_code=200,
        content_type="text/html; charset=utf-8",
        body_sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/body.bin",
    )
    shared_doc = SnapshotDoc(
        url="https://example.org/shared",
        content_type="text/html; charset=utf-8",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="shared/body.bin",
        captured_xhr=[shared_xhr],
    )
    shared_bundle = SnapshotBundle(
        bundle_id="bnd_shared",
        source_id="src_shared",
        fetched_at=datetime(2026, 12, 9, 22, 0, 0, tzinfo=UTC),
        documents=[shared_doc],
    )
    shared_reader = SnapshotReader.from_mapping(shared_bundle, {"shared/body.bin": html_bytes})
    staged_shared = prepare_run_dir(
        run_base_dir=run_base_dir,
        run_id="run_shared",
        extractor_source=extractor_source,
        bundle=shared_bundle,
        reader=shared_reader,
        max_records=10,
    )
    try:
        staged_shared_file = staged_shared.files_dir / "shared" / "body.bin"
        assert staged_shared_file.read_bytes() == html_bytes
        assert stat.S_IMODE(staged_shared_file.stat().st_mode) == 0o644
    finally:
        cleanup_run_dir(staged_shared.run_dir)

    # 7. cleanup_run_dir refuses to follow a symlink pointing to an external directory.
    external_dir = tmp_path / "do_not_delete"
    external_dir.mkdir()
    sentinel = external_dir / "keep.txt"
    sentinel.write_text("safe", encoding="utf-8")
    symlink_dir = run_base_dir / "faren-sb-symlink"
    symlink_dir.symlink_to(external_dir)
    cleanup_run_dir(symlink_dir)
    assert external_dir.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "safe"


def test_read_sandbox_outputs_happy_path_and_logs(tmp_path: Path) -> None:
    """Valid output.json list and logs.jsonl entries parse cleanly with strict LF splitting."""
    assert DEFAULT_MAX_LOG_BYTES == 1_048_576
    assert DEFAULT_MAX_LOG_ENTRIES == 1_000

    output_path = tmp_path / "output.json"
    logs_path = tmp_path / "logs.jsonl"

    expected_records: list[dict[str, Any]] = [
        {
            "id": "rec-1",
            "title": "Merhaba Dünya Bursu",
            "score": 98.5,
            "count": 3,
            "active": True,
            "notes": None,
            "nested": {"tags": ["grant", "2026"]},
        },
        {"id": "rec-2", "title": "Second Entry"},
    ]
    output_path.write_text(
        json.dumps(expected_records, allow_nan=False, ensure_ascii=False),
        encoding="utf-8",
    )

    # Include raw U+2028/U+2029 inside a JSON string (ensure_ascii=False, matching harness.py)
    # to prove JSONL splitting uses strictly "\n" rather than str.splitlines().
    unicode_sep_msg = "line\u2028separator\u2029preserved"
    logs_payload = (
        json.dumps({"level": "debug", "message": "started"}, ensure_ascii=False)
        + "\n"
        + "\n"
        + json.dumps({"level": "info", "message": unicode_sep_msg}, ensure_ascii=False)
        + "\r\n"
        + json.dumps({"level": "warn", "message": "minor warning"}, ensure_ascii=False)
        + "\n"
        + json.dumps({"level": "error", "message": "non-fatal detail"}, ensure_ascii=False)
    )
    logs_path.write_bytes(logs_payload.encode("utf-8"))

    parsed = read_sandbox_outputs(
        output_path=output_path,
        logs_path=logs_path,
        max_output_bytes=65_536,
        max_records=100,
    )
    assert isinstance(parsed, ParsedSandboxOutput)
    status_as_sandbox_status: SandboxStatus = parsed.status
    assert status_as_sandbox_status == "ok"
    assert parsed.records == expected_records
    assert parsed.error_detail == ""
    assert parsed.logs == [
        SandboxLogEntry(level="debug", message="started"),
        SandboxLogEntry(level="info", message=unicode_sep_msg),
        SandboxLogEntry(level="warn", message="minor warning"),
        SandboxLogEntry(level="error", message="non-fatal detail"),
    ]

    with pytest.raises(FrozenInstanceError):
        parsed.status = "validation_error"  # type: ignore[misc]

    # Empty JSON array "[]" is valid (unlike empty file ""), and missing logs.jsonl yields logs=[].
    empty_list_path = tmp_path / "empty_list.json"
    empty_list_path.write_text("[]", encoding="utf-8")
    empty_parsed = read_sandbox_outputs(
        output_path=empty_list_path,
        logs_path=tmp_path / "nonexistent_logs.jsonl",
        max_output_bytes=65_536,
        max_records=10,
    )
    assert empty_parsed.status == "ok"
    assert empty_parsed.records == []
    assert empty_parsed.logs == []
    assert empty_parsed.error_detail == ""


def test_read_sandbox_outputs_stat_oversized_before_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """output.json larger than max_output_bytes is rejected via fstat before read; exact passes."""
    output_path = tmp_path / "output.json"
    logs_path = tmp_path / "logs.jsonl"
    logs_path.write_text(
        json.dumps({"level": "info", "message": "before oversized check"}) + "\n",
        encoding="utf-8",
    )

    records = [{"id": "rec-exact", "payload": "x" * 64}]
    exact_bytes = json.dumps(records, allow_nan=False).encode("utf-8")
    output_path.write_bytes(exact_bytes)

    # Exact max_output_bytes boundary succeeds.
    exact_res = read_sandbox_outputs(
        output_path=output_path,
        logs_path=logs_path,
        max_output_bytes=len(exact_bytes),
        max_records=10,
    )
    assert exact_res.status == "ok"
    assert exact_res.records == records
    assert exact_res.error_detail == ""
    assert exact_res.logs == [SandboxLogEntry(level="info", message="before oversized check")]

    # File size == max_output_bytes + 1 fails via fstat BEFORE os.fdopen / read on output_path.
    oversized_bytes = exact_bytes + b" "
    output_path.write_bytes(oversized_bytes)
    real_fdopen = os.fdopen
    fdopen_calls = 0

    def _counting_fdopen(fd: int, *args: Any, **kwargs: Any) -> Any:
        nonlocal fdopen_calls
        fdopen_calls += 1
        return real_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", _counting_fdopen)
    oversized_res = read_sandbox_outputs(
        output_path=output_path,
        logs_path=logs_path,
        max_output_bytes=len(exact_bytes),
        max_records=10,
    )
    monkeypatch.undo()
    assert oversized_res.status == "oversized_output"
    assert oversized_res.records == []
    assert oversized_res.logs == [SandboxLogEntry(level="info", message="before oversized check")]
    assert "max_output_bytes" in oversized_res.error_detail
    # Only logs_path was opened via os.fdopen; output_path was rejected on fstat prior to read.
    assert fdopen_calls == 1

    # TOCTOU defense (a4): if file grows past max_output_bytes after fstat, bounded read rejects it.
    real_fstat = os.fstat
    output_stat = output_path.stat()

    class _UnderReportedStat:
        def __init__(self, wrapped: os.stat_result) -> None:
            self._wrapped = wrapped
            self.st_mode = wrapped.st_mode
            self.st_size = 1

    def _fake_fstat(fd: int) -> Any:
        st = real_fstat(fd)
        if st.st_ino == output_stat.st_ino and st.st_dev == output_stat.st_dev:
            return _UnderReportedStat(st)
        return st

    monkeypatch.setattr(os, "fstat", _fake_fstat)
    toctou_res = read_sandbox_outputs(
        output_path=output_path,
        logs_path=logs_path,
        max_output_bytes=len(exact_bytes),
        max_records=10,
    )
    assert toctou_res.status == "oversized_output"
    assert toctou_res.records == []
    assert "max_output_bytes" in toctou_res.error_detail


def test_read_sandbox_outputs_rejects_symlinks_non_regular_files_and_hostile_json_payloads(
    tmp_path: Path,
) -> None:
    """Every ADR-001 R3 symlink, non-regular file, and hostile JSON payload -> validation_error."""
    valid_output_bytes = b'[{"id": "ok"}]'
    valid_logs_bytes = b'{"level": "info", "message": "ok"}\n'

    # (a) Symlinks (valid & dangling) and non-regular files (dir, FIFO) at output_path or logs_path.
    target_json = tmp_path / "target.json"
    target_json.write_bytes(valid_output_bytes)
    target_logs = tmp_path / "target.jsonl"
    target_logs.write_bytes(valid_logs_bytes)

    good_output = tmp_path / "good_output.json"
    good_output.write_bytes(valid_output_bytes)
    good_logs = tmp_path / "good_logs.jsonl"
    good_logs.write_bytes(valid_logs_bytes)

    output_symlink = tmp_path / "output_symlink.json"
    output_symlink.symlink_to(target_json)
    output_dangling = tmp_path / "output_dangling.json"
    output_dangling.symlink_to(tmp_path / "does_not_exist.json")
    logs_symlink = tmp_path / "logs_symlink.jsonl"
    logs_symlink.symlink_to(target_logs)
    logs_dangling = tmp_path / "logs_dangling.jsonl"
    logs_dangling.symlink_to(tmp_path / "does_not_exist.jsonl")

    output_dir = tmp_path / "output_dir"
    output_dir.mkdir()
    logs_dir = tmp_path / "logs_dir"
    logs_dir.mkdir()

    output_fifo = tmp_path / "output_fifo"
    os.mkfifo(output_fifo)
    logs_fifo = tmp_path / "logs_fifo"
    os.mkfifo(logs_fifo)

    fs_cases: list[tuple[str, Path, Path]] = [
        ("output_symlink", output_symlink, good_logs),
        ("output_dangling_symlink", output_dangling, good_logs),
        ("logs_symlink", good_output, logs_symlink),
        ("logs_dangling_symlink", good_output, logs_dangling),
        ("output_directory", output_dir, good_logs),
        ("logs_directory", good_output, logs_dir),
        ("output_fifo", output_fifo, good_logs),
        ("logs_fifo", good_output, logs_fifo),
        ("missing_output", tmp_path / "missing_output.json", good_logs),
    ]
    for case_name, out_p, log_p in fs_cases:
        res = read_sandbox_outputs(
            output_path=out_p,
            logs_path=log_p,
            max_output_bytes=65_536,
            max_records=100,
        )
        assert res.status == "validation_error", case_name
        assert res.records == [], case_name
        assert res.error_detail.strip() != "", case_name

    # (b)-(j) Every hostile JSON / encoding / shape / limit payload on output_path.
    giant_int_digits = "1" + "0" * 5000
    hostile_payloads: list[tuple[str, bytes, int]] = [
        # (b) deeply nested JSON (explicit depth cap + CPython RecursionError)
        ("deep_list_2000", ("[" * 2000 + "]" * 2000).encode("utf-8"), 100),
        (
            "deep_dict_2000",
            ("[" + '{"a":' * 2000 + "1" + "}" * 2000 + "]").encode("utf-8"),
            100,
        ),
        ("deep_list_12000_recursion", ("[" * 12_000 + "]" * 12_000).encode("utf-8"), 100),
        # (c) giant integer strings (positive & negative)
        ("giant_int_pos", f'[{{"n": {giant_int_digits}}}]'.encode(), 100),
        ("giant_int_neg", f'[{{"n": -{giant_int_digits}}}]'.encode(), 100),
        # (d) NaN / Infinity / -Infinity / float overflow to inf
        ("nan_constant", b'[{"v": NaN}]', 100),
        ("pos_infinity_constant", b'[{"v": Infinity}]', 100),
        ("neg_infinity_constant", b'[{"v": -Infinity}]', 100),
        ("float_overflow_inf", b'[{"v": 1e500}]', 100),
        ("float_overflow_neg_inf", b'[{"v": -1e500}]', 100),
        # (e) non-list JSON objects / primitives
        ("json_object_root", b'{"id": "not-a-list"}', 100),
        ("json_string_root", b'"not-a-list"', 100),
        ("json_int_root", b"42", 100),
        ("json_null_root", b"null", 100),
        # (f) list containing non-dict items
        ("non_dict_str_item", b'[{"id": "ok"}, "not-a-dict"]', 100),
        ("non_dict_int_item", b"[123]", 100),
        ("non_dict_null_item", b"[null]", 100),
        ("non_dict_list_item", b"[[]]", 100),
        # (g) len(records) > max_records
        ("exceeds_max_records", json.dumps([{"i": i} for i in range(6)]).encode("utf-8"), 5),
        # (h) truncated / malformed JSON
        ("truncated_json", b'[{"id": 1', 100),
        ("trailing_comma_json", b'[{"id": 1},]', 100),
        ("garbage_json", b"{not valid json", 100),
        # (i) invalid UTF-8 bytes
        ("invalid_utf8_raw", b"\xff\xfe\xfd", 100),
        ("invalid_utf8_in_json", b'[{"k": "\x80"}]', 100),
        # (j) empty & whitespace-only output.json
        ("empty_file", b"", 100),
        ("whitespace_only_file", b"   \n\t  ", 100),
    ]
    payload_file = tmp_path / "hostile_output.json"
    for case_name, raw_payload, max_records in hostile_payloads:
        payload_file.write_bytes(raw_payload)
        res = read_sandbox_outputs(
            output_path=payload_file,
            logs_path=good_logs,
            max_output_bytes=1_048_576,
            max_records=max_records,
        )
        assert res.status == "validation_error", case_name
        assert res.records == [], case_name
        assert res.error_detail.strip() != "", case_name

    # Exact max_records boundary succeeds.
    payload_file.write_bytes(json.dumps([{"i": i} for i in range(5)]).encode("utf-8"))
    exact_rec_res = read_sandbox_outputs(
        output_path=payload_file,
        logs_path=good_logs,
        max_output_bytes=1_048_576,
        max_records=5,
    )
    assert exact_rec_res.status == "ok"
    assert len(exact_rec_res.records) == 5

    # Giant integer guard still enforces cap even if interpreter limit was previously disabled (0).
    prev_int_limit = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(0)
        payload_file.write_bytes(f'[{{"n": {giant_int_digits}}}]'.encode())
        disabled_limit_res = read_sandbox_outputs(
            output_path=payload_file,
            logs_path=good_logs,
            max_output_bytes=1_048_576,
            max_records=10,
        )
        assert disabled_limit_res.status == "validation_error"
        assert disabled_limit_res.records == []
        assert disabled_limit_res.error_detail.strip() != ""
        assert 0 < sys.get_int_max_str_digits() <= 4_300
    finally:
        sys.set_int_max_str_digits(prev_int_limit)

    # Invalid configuration arguments raise ValueError / TypeError upfront.
    for bad_kwargs in (
        {"max_output_bytes": 0, "max_records": 10},
        {"max_output_bytes": True, "max_records": 10},
        {"max_output_bytes": 1024, "max_records": 0},
        {"max_output_bytes": 1024, "max_records": False},
        {"max_output_bytes": 1024, "max_records": 10, "max_log_bytes": 0},
        {"max_output_bytes": 1024, "max_records": 10, "max_log_entries": 0},
    ):
        with pytest.raises(ValueError):
            read_sandbox_outputs(
                output_path=good_output,
                logs_path=good_logs,
                **bad_kwargs,
            )

    with pytest.raises(TypeError, match="output_path"):
        read_sandbox_outputs(
            output_path="not-a-path",  # type: ignore[arg-type]
            logs_path=good_logs,
            max_output_bytes=1024,
            max_records=10,
        )
    with pytest.raises(TypeError, match="logs_path"):
        read_sandbox_outputs(
            output_path=good_output,
            logs_path="not-a-path",  # type: ignore[arg-type]
            max_output_bytes=1024,
            max_records=10,
        )


def test_read_sandbox_outputs_tolerates_corrupt_or_oversized_logs_gracefully(
    tmp_path: Path,
) -> None:
    """Corrupt, hostile, oversized, or overly numerous logs.jsonl lines never crash or fail ok."""
    output_path = tmp_path / "output.json"
    expected_records = [{"id": "rec-1", "title": "Valid Record"}]
    output_path.write_text(json.dumps(expected_records), encoding="utf-8")

    # 1. Mixed valid, corrupt, non-UTF-8, hostile JSON, and schema-invalid lines in logs.jsonl.
    logs_path = tmp_path / "mixed_logs.jsonl"
    raw_lines: list[bytes] = [
        b'{"level": "info", "message": "first-valid"}',
        b"\xff\xfe invalid utf-8 line",
        b"{truncated json line",
        ("[" * 12_000 + "]" * 12_000).encode("utf-8"),
        f'{{"level": "info", "message": {"1" + "0" * 5000}}}'.encode(),
        b'{"level": "info", "message": NaN}',
        b'["not", "a", "dict"]',
        b'{"level": "critical", "message": "bad-level"}',
        b'{"level": "info", "message": "extra-field", "rogue": 1}',
        b'{"level": "info", "message": 12345}',
        json.dumps(
            {"level": "warn", "message": "second\u2028valid\u2029entry"},
            ensure_ascii=False,
        ).encode("utf-8"),
    ]
    logs_path.write_bytes(b"\n".join(raw_lines) + b"\n")

    mixed_res = read_sandbox_outputs(
        output_path=output_path,
        logs_path=logs_path,
        max_output_bytes=65_536,
        max_records=10,
    )
    assert mixed_res.status == "ok"
    assert mixed_res.records == expected_records
    assert mixed_res.error_detail == ""
    assert mixed_res.logs == [
        SandboxLogEntry(level="info", message="first-valid"),
        SandboxLogEntry(level="warn", message="second\u2028valid\u2029entry"),
    ]

    # 2. Oversized logs.jsonl exceeding max_log_bytes keeps earlier lines and bounds host RAM.
    oversized_logs_path = tmp_path / "oversized_logs.jsonl"
    first_line = b'{"level": "info", "message": "kept-before-cap"}\n'
    giant_line = b'{"level": "info", "message": "' + (b"A" * 200_000) + b'"}\n'
    oversized_logs_path.write_bytes(first_line + giant_line)

    bounded_res = read_sandbox_outputs(
        output_path=output_path,
        logs_path=oversized_logs_path,
        max_output_bytes=65_536,
        max_records=10,
        max_log_bytes=256,
    )
    assert bounded_res.status == "ok"
    assert bounded_res.records == expected_records
    assert bounded_res.logs == [SandboxLogEntry(level="info", message="kept-before-cap")]

    # Single giant line without a newline inside max_log_bytes yields logs=[] and keeps records.
    single_giant_logs = tmp_path / "single_giant.jsonl"
    single_giant_logs.write_bytes(giant_line)
    single_giant_res = read_sandbox_outputs(
        output_path=output_path,
        logs_path=single_giant_logs,
        max_output_bytes=65_536,
        max_records=10,
        max_log_bytes=256,
    )
    assert single_giant_res.status == "ok"
    assert single_giant_res.records == expected_records
    assert single_giant_res.logs == []

    # 3. Excess valid lines are capped strictly at max_log_entries in order.
    many_logs_path = tmp_path / "many_logs.jsonl"
    many_logs_path.write_text(
        "\n".join(json.dumps({"level": "debug", "message": f"entry-{i}"}) for i in range(50))
        + "\n",
        encoding="utf-8",
    )
    capped_entries_res = read_sandbox_outputs(
        output_path=output_path,
        logs_path=many_logs_path,
        max_output_bytes=65_536,
        max_records=10,
        max_log_entries=5,
    )
    assert capped_entries_res.status == "ok"
    assert capped_entries_res.records == expected_records
    assert capped_entries_res.logs == [
        SandboxLogEntry(level="debug", message=f"entry-{i}") for i in range(5)
    ]


class _FakeStreamReader:
    """Chunked async byte stream double tracking total bytes drained and EOF."""

    def __init__(
        self,
        chunks: list[bytes] | bytes = b"",
        *,
        block_until: asyncio.Event | None = None,
    ) -> None:
        if isinstance(chunks, bytes):
            self._chunks: list[bytes] = [chunks] if chunks else []
        else:
            self._chunks = [c for c in chunks if c]
        self._block_until = block_until
        self._buffer = bytearray()
        self.bytes_drained = 0
        self.eof_reached = False

    async def read(self, n: int = -1) -> bytes:
        if n == 0:
            return b""
        while not self._buffer and self._chunks:
            self._buffer.extend(self._chunks.pop(0))
            await asyncio.sleep(0)
        if self._buffer:
            if n < 0 or n >= len(self._buffer):
                out = bytes(self._buffer)
                self._buffer.clear()
            else:
                out = bytes(self._buffer[:n])
                del self._buffer[:n]
            self.bytes_drained += len(out)
            return out
        if self._block_until is not None and not self._block_until.is_set():
            await self._block_until.wait()
        self.eof_reached = True
        return b""


class _FakeSubprocess:
    """In-memory subprocess double behaving like asyncio.subprocess.Process."""

    def __init__(
        self,
        *,
        returncode: int = 0,
        stdout: bytes | list[bytes] = b"",
        stderr: bytes | list[bytes] = b"",
        hang: bool = False,
        ignore_terminate: bool = False,
        on_start: Any = None,
    ) -> None:
        self._final_rc = returncode
        self._hang = hang
        self._ignore_terminate = ignore_terminate
        self._done = asyncio.Event()
        if not hang:
            self._done.set()
        self._stdout = _FakeStreamReader(stdout, block_until=self._done if hang else None)
        self._stderr = _FakeStreamReader(stderr, block_until=self._done if hang else None)
        self._returncode: int | None = None if hang else returncode
        self.terminated = False
        self.killed = False
        self.waited = False
        if on_start is not None:
            on_start()

    @property
    def stdout(self) -> _FakeStreamReader:
        return self._stdout

    @property
    def stderr(self) -> _FakeStreamReader:
        return self._stderr

    @property
    def returncode(self) -> int | None:
        return self._returncode

    async def wait(self) -> int:
        await self._done.wait()
        self.waited = True
        if self._returncode is None:
            self._returncode = self._final_rc
        return self._returncode

    def terminate(self) -> None:
        if self._returncode is not None:
            raise ProcessLookupError("Fake process already exited")
        self.terminated = True
        if not self._ignore_terminate:
            self._returncode = -15
            self._done.set()

    def kill(self) -> None:
        if self._returncode is not None:
            raise ProcessLookupError("Fake process already exited")
        self.killed = True
        self._returncode = -9
        self._done.set()

    def finish(self, returncode: int | None = None) -> None:
        if self._returncode is None:
            self._returncode = self._final_rc if returncode is None else returncode
            self._done.set()


def _extract_mount_host_path(argv: tuple[str, ...], container_target: str) -> Path:
    """Extract the host path from `-v <host>:<container_target>[:mode]` in docker run argv."""
    for idx, token in enumerate(argv):
        if token == "-v" and idx + 1 < len(argv):
            mount_spec = argv[idx + 1]
            parts = mount_spec.split(":")
            if len(parts) >= 2 and parts[1] == container_target:
                return Path(parts[0])
    raise AssertionError(f"Mount for {container_target!r} not found in argv: {argv!r}")


def _make_code_request(
    bundle: SnapshotBundle,
    *,
    run_id: str = "run_docker_001",
    source: str = "def extract(reader, log):\n    return []\n",
    timeout_s: float = 5.0,
    max_output_bytes: int = 65_536,
    max_records: int = 100,
) -> SandboxRequest:
    return SandboxRequest(
        run_id=run_id,
        extractor=ExtractorCode(source=source),
        snapshot=bundle,
        timeout_s=timeout_s,
        max_output_bytes=max_output_bytes,
        max_records=max_records,
    )


async def test_docker_runner_rejects_builtin_extractor_ref(tmp_path: Path) -> None:
    """DockerSandboxRunner rejects BuiltinExtractorRef and invalid config without invoking CLI."""
    assert DEFAULT_CLI_TIMEOUT_S == 10.0

    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)
    invocations: list[tuple[str, ...]] = []

    async def _recording_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        invocations.append(argv)
        return _FakeSubprocess(returncode=0)

    runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        exec_fn=_recording_exec,
    )
    assert isinstance(runner, SandboxRunner)

    builtin_request = SandboxRequest(
        run_id="run_reject_builtin",
        extractor=BuiltinExtractorRef(builtin_id="demo_v1"),
        snapshot=bundle,
    )
    with pytest.raises(SandboxConfigurationError, match="ExtractorCode"):
        await runner.run(builtin_request)

    assert invocations == []
    assert not run_base_dir.exists()

    # Constructor input validation raises SandboxConfigurationError.
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(cast(DockerSandboxConfig, object()), lambda _b: reader)
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, cast(Any, "not-callable"))
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, cli_timeout_s=0.0)
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, cli_timeout_s=True)
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, cli_timeout_s=float("nan"))
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, max_stderr_tail_chars=0)
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, max_stderr_tail_chars=False)
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, semaphore=cast(Any, "not-sem"))
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, clock=cast(Any, "not-callable"))
    with pytest.raises(SandboxConfigurationError):
        DockerSandboxRunner(config, lambda _b: reader, exec_fn=cast(Any, "not-callable"))

    # Misconfigured reader_factory returning non-SnapshotReader raises SandboxConfigurationError.
    async def _image_ok_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    bad_reader_runner = DockerSandboxRunner(
        config,
        cast(Any, lambda _b: "not-a-reader"),
        exec_fn=_image_ok_exec,
    )
    with pytest.raises(SandboxConfigurationError, match="SnapshotReader"):
        await bad_reader_runner.run(_make_code_request(bundle, run_id="run_bad_reader"))


async def test_docker_runner_returns_sandbox_unavailable_when_daemon_down_or_image_missing_or_digest_mismatch(  # noqa: E501
    tmp_path: Path,
) -> None:
    """Daemon down, missing binary, missing image, or digest mismatch -> sandbox_unavailable."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"

    # 1. Daemon unreachable
    daemon_calls: list[tuple[str, ...]] = []

    async def _daemon_down_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        assert kwargs.get("stdin") == asyncio.subprocess.DEVNULL
        daemon_calls.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(
                returncode=1,
                stderr=b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
            )
        raise AssertionError(f"docker run must not execute when daemon is down: {argv!r}")

    daemon_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=run_base_dir),
        lambda _b: reader,
        exec_fn=_daemon_down_exec,
    )
    daemon_res = await daemon_runner.run(_make_code_request(bundle, run_id="run_daemon_down"))
    assert daemon_res.status == "sandbox_unavailable"
    assert daemon_res.records == []
    assert daemon_res.oom_killed is False
    assert daemon_res.exit_code == -1
    assert "docker daemon" in daemon_res.stderr_tail.lower()
    assert len(daemon_calls) == 1
    assert daemon_calls[0][1:3] == ("image", "inspect")
    assert not run_base_dir.exists()

    # 2. Docker binary missing (FileNotFoundError)
    async def _missing_bin_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = (argv, kwargs)
        raise FileNotFoundError("docker not found")

    missing_bin_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=run_base_dir, docker_bin="/nonexistent/docker"),
        lambda _b: reader,
        exec_fn=_missing_bin_exec,
    )
    missing_bin_res = await missing_bin_runner.run(_make_code_request(bundle, run_id="run_no_bin"))
    assert missing_bin_res.status == "sandbox_unavailable"
    assert missing_bin_res.records == []
    assert missing_bin_res.oom_killed is False
    assert missing_bin_res.exit_code == -1
    assert "/nonexistent/docker" in missing_bin_res.stderr_tail

    # 3. Missing local sandbox image (never auto-pulls; actionable `faren sandbox build` message)
    missing_img_calls: list[tuple[str, ...]] = []

    async def _missing_img_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        assert kwargs.get("stdin") == asyncio.subprocess.DEVNULL
        missing_img_calls.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(
                returncode=1,
                stderr=b"Error: No such image: faren-sandbox:latest\n",
            )
        raise AssertionError(f"docker run must not execute when image is missing: {argv!r}")

    missing_img_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=run_base_dir),
        lambda _b: reader,
        exec_fn=_missing_img_exec,
    )
    missing_img_res = await missing_img_runner.run(_make_code_request(bundle, run_id="run_no_img"))
    assert missing_img_res.status == "sandbox_unavailable"
    assert missing_img_res.records == []
    assert missing_img_res.oom_killed is False
    assert missing_img_res.exit_code == -1
    assert "faren sandbox build" in missing_img_res.stderr_tail
    assert len(missing_img_calls) == 1
    assert not run_base_dir.exists()

    # 4. Digest mismatch against expected_image_id
    mismatch_calls: list[tuple[str, ...]] = []

    async def _mismatch_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        mismatch_calls.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_OTHER_IMAGE_ID}\n".encode())
        raise AssertionError(f"docker run must not execute on digest mismatch: {argv!r}")

    mismatch_runner = DockerSandboxRunner(
        DockerSandboxConfig(
            run_base_dir=run_base_dir,
            expected_image_id=_VALID_IMAGE_ID,
        ),
        lambda _b: reader,
        exec_fn=_mismatch_exec,
    )
    mismatch_res = await mismatch_runner.run(_make_code_request(bundle, run_id="run_mismatch"))
    assert mismatch_res.status == "sandbox_unavailable"
    assert mismatch_res.records == []
    assert mismatch_res.oom_killed is False
    assert mismatch_res.exit_code == -1
    assert "mismatch" in mismatch_res.stderr_tail.lower()
    assert _VALID_IMAGE_ID in mismatch_res.stderr_tail
    assert _OTHER_IMAGE_ID in mismatch_res.stderr_tail
    assert len(mismatch_calls) == 1
    assert not run_base_dir.exists()

    # 5. Malformed Image ID returned by docker image inspect
    async def _bad_id_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=b"faren-sandbox:latest\n")
        raise AssertionError(f"docker run must not execute on invalid Image ID: {argv!r}")

    bad_id_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=run_base_dir),
        lambda _b: reader,
        exec_fn=_bad_id_exec,
    )
    bad_id_res = await bad_id_runner.run(_make_code_request(bundle, run_id="run_bad_id"))
    assert bad_id_res.status == "sandbox_unavailable"
    assert bad_id_res.records == []
    assert bad_id_res.exit_code == -1


async def test_docker_runner_classifies_cli_125_without_container_as_sandbox_unavailable_but_extractor_exit_125_as_extractor_error(  # noqa: E501
    tmp_path: Path,
) -> None:
    """A-R1: State-based inspect classifies CLI 125/created/Error vs real extractor exit codes."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)

    # Case 1: Docker CLI exits 125 and container is absent -> sandbox_unavailable.
    cli_125_cmds: list[tuple[str, ...]] = []

    async def _cli_125_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        cli_125_cmds.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(
                returncode=125,
                stderr=b"docker: Error response from daemon: invalid mount config\n",
            )
        if argv[1] == "inspect":
            return _FakeSubprocess(
                returncode=1,
                stderr=b"Error: No such object: faren-sb-run_cli_125\n",
            )
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=1, stderr=b"Error: No such container\n")
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_cli_125 = DockerSandboxRunner(config, lambda _b: reader, exec_fn=_cli_125_exec)
    res_cli_125 = await runner_cli_125.run(_make_code_request(bundle, run_id="run_cli_125"))
    assert res_cli_125.status == "sandbox_unavailable"
    assert res_cli_125.records == []
    assert res_cli_125.oom_killed is False
    assert "invalid mount config" in res_cli_125.stderr_tail
    assert any(cmd[1:3] == ("rm", "-f") for cmd in cli_125_cmds)
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Case 2: Container created but never started (Status="created") -> sandbox_unavailable
    async def _created_only_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(returncode=127, stderr=b"OCI runtime create failed\n")
        if argv[1] == "inspect":
            state = {"Status": "created", "ExitCode": 127, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_created = DockerSandboxRunner(config, lambda _b: reader, exec_fn=_created_only_exec)
    res_created = await runner_created.run(_make_code_request(bundle, run_id="run_created"))
    assert res_created.status == "sandbox_unavailable"
    assert res_created.records == []
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Case 3: Non-empty State.Error even with ExitCode=0 -> sandbox_unavailable
    async def _state_error_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            state = {
                "Status": "exited",
                "ExitCode": 0,
                "OOMKilled": False,
                "Error": "shim terminated unexpectedly",
            }
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_state_err = DockerSandboxRunner(config, lambda _b: reader, exec_fn=_state_error_exec)
    res_state_err = await runner_state_err.run(_make_code_request(bundle, run_id="run_state_err"))
    assert res_state_err.status == "sandbox_unavailable"
    assert res_state_err.records == []
    assert "shim terminated unexpectedly" in res_state_err.stderr_tail
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Case 3b: Container still "running" with ExitCode=0 after CLI disconnect -> unavailable.
    async def _running_disconnect_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            state = {"Status": "running", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_disconnect = DockerSandboxRunner(
        config, lambda _b: reader, exec_fn=_running_disconnect_exec
    )
    res_disconnect = await runner_disconnect.run(
        _make_code_request(bundle, run_id="run_disconnect")
    )
    assert res_disconnect.status == "sandbox_unavailable"
    assert res_disconnect.records == []
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Case 4: Container actually ran and exited 125 with Error="" -> extractor_error (with logs!)
    async def _extractor_125_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            logs_host = _extract_mount_host_path(argv, "/out/logs.jsonl")
            logs_host.write_text(
                json.dumps({"level": "warn", "message": "about to exit 125"}) + "\n",
                encoding="utf-8",
            )
            return _FakeSubprocess(returncode=125, stderr=b"Extractor raised custom exit 125\n")
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 125, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_ext_125 = DockerSandboxRunner(config, lambda _b: reader, exec_fn=_extractor_125_exec)
    res_ext_125 = await runner_ext_125.run(_make_code_request(bundle, run_id="run_ext_125"))
    assert res_ext_125.status == "extractor_error"
    assert res_ext_125.exit_code == 125
    assert res_ext_125.records == []
    assert res_ext_125.oom_killed is False
    assert res_ext_125.logs == [SandboxLogEntry(level="warn", message="about to exit 125")]
    assert "Extractor raised custom exit 125" in res_ext_125.stderr_tail
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Case 5: Harness exit 65 -> validation_error; exit 66 -> oversized_output (preserving logs)
    for harness_rc, expected_status in ((65, "validation_error"), (66, "oversized_output")):

        async def _harness_code_exec(
            *argv: str,
            _rc: int = harness_rc,
            **kwargs: Any,
        ) -> _FakeSubprocess:
            _ = kwargs
            if argv[1:3] == ("image", "inspect"):
                return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
            if argv[1] == "run":
                logs_host = _extract_mount_host_path(argv, "/out/logs.jsonl")
                logs_host.write_text(
                    json.dumps({"level": "info", "message": f"before-exit-{_rc}"}) + "\n",
                    encoding="utf-8",
                )
                return _FakeSubprocess(returncode=_rc, stderr=f"harness exit {_rc}\n".encode())
            if argv[1] == "inspect":
                state = {"Status": "exited", "ExitCode": _rc, "OOMKilled": False, "Error": ""}
                return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
            if argv[1:3] == ("rm", "-f"):
                return _FakeSubprocess(returncode=0)
            raise AssertionError(f"Unexpected docker command: {argv!r}")

        harness_runner = DockerSandboxRunner(config, lambda _b: reader, exec_fn=_harness_code_exec)
        harness_res = await harness_runner.run(
            _make_code_request(bundle, run_id=f"run_harness_{harness_rc}")
        )
        assert harness_res.status == expected_status
        assert harness_res.exit_code == harness_rc
        assert harness_res.records == []
        assert harness_res.oom_killed is False
        assert harness_res.logs == [
            SandboxLogEntry(level="info", message=f"before-exit-{harness_rc}")
        ]
        assert f"harness exit {harness_rc}" in harness_res.stderr_tail
        assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_bounds_stalled_helper_cli_calls_without_hanging(
    tmp_path: Path,
) -> None:
    """A-R3: Hanging image inspect, container inspect, or rm -f abort within cli_timeout_s."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)

    # 1. Hanging `docker image inspect` aborts within cli_timeout_s and kills child process.
    stalled_image_inspect_proc = _FakeSubprocess(hang=True)

    async def _hanging_image_inspect_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return stalled_image_inspect_proc
        raise AssertionError(f"Unexpected command after image inspect timeout: {argv!r}")

    runner_img_stall = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.05,
        exec_fn=_hanging_image_inspect_exec,
    )
    t0 = time.monotonic()
    img_stall_res = await runner_img_stall.run(_make_code_request(bundle, run_id="run_img_stall"))
    elapsed_img = time.monotonic() - t0
    assert elapsed_img < 1.0
    assert img_stall_res.status == "sandbox_unavailable"
    assert img_stall_res.records == []
    assert img_stall_res.exit_code == -1
    assert "timed out" in img_stall_res.stderr_tail.lower()
    assert stalled_image_inspect_proc.killed is True
    assert stalled_image_inspect_proc.waited is True

    # 2. Hanging `docker inspect` after exit 0 aborts cleanly, kills child, runs rm -f & cleanup.
    stalled_state_inspect_proc = _FakeSubprocess(hang=True)
    rm_called_after_inspect_stall = False

    async def _hanging_state_inspect_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        nonlocal rm_called_after_inspect_stall
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            out_host.write_text('[{"id": "should-not-trust"}]', encoding="utf-8")
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            return stalled_state_inspect_proc
        if argv[1:3] == ("rm", "-f"):
            rm_called_after_inspect_stall = True
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_inspect_stall = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.05,
        exec_fn=_hanging_state_inspect_exec,
    )
    t1 = time.monotonic()
    inspect_stall_res = await runner_inspect_stall.run(
        _make_code_request(bundle, run_id="run_inspect_stall")
    )
    elapsed_inspect = time.monotonic() - t1
    assert elapsed_inspect < 1.0
    assert inspect_stall_res.status == "sandbox_unavailable"
    assert inspect_stall_res.records == []
    assert stalled_state_inspect_proc.killed is True
    assert stalled_state_inspect_proc.waited is True
    assert rm_called_after_inspect_stall is True
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 3. Hanging `docker rm -f` in finally aborts within cli_timeout_s, kills proc, deletes run_dir.
    stalled_rm_proc = _FakeSubprocess(hang=True)

    async def _hanging_rm_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            out_host.write_text('[{"id": "ok-despite-rm-hang"}]', encoding="utf-8")
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return stalled_rm_proc
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_rm_stall = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.05,
        exec_fn=_hanging_rm_exec,
    )
    t2 = time.monotonic()
    rm_stall_res = await runner_rm_stall.run(_make_code_request(bundle, run_id="run_rm_stall"))
    elapsed_rm = time.monotonic() - t2
    assert elapsed_rm < 1.0
    assert rm_stall_res.status == "ok"
    assert rm_stall_res.records == [{"id": "ok-despite-rm-hang"}]
    assert stalled_rm_proc.killed is True
    assert stalled_rm_proc.waited is True
    assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_checks_oom_killed_even_on_exit_zero(tmp_path: Path) -> None:
    """ExitCode=0 + State.OOMKilled=true -> oom_killed, records=[], docker rm -f, rmtree."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)
    commands: list[tuple[str, ...]] = []
    captured_run_dir: list[Path] = []

    async def _silent_oom_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        commands.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            logs_host = _extract_mount_host_path(argv, "/out/logs.jsonl")
            captured_run_dir.append(out_host.parent)
            # Container writes valid output AND exits 0, yet a child process was OOM-killed.
            out_host.write_text('[{"id": "partial-corrupt-record"}]', encoding="utf-8")
            logs_host.write_text(
                json.dumps({"level": "info", "message": "before-child-oom"}) + "\n",
                encoding="utf-8",
            )
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": True, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner = DockerSandboxRunner(config, lambda _b: reader, exec_fn=_silent_oom_exec)
    res = await runner.run(_make_code_request(bundle, run_id="run_silent_oom"))

    assert res.status == "oom_killed"
    assert res.oom_killed is True
    assert res.records == []
    assert res.exit_code == 0
    assert res.logs == [SandboxLogEntry(level="info", message="before-child-oom")]
    assert [cmd[1] for cmd in commands] == ["image", "run", "inspect", "rm"]
    assert commands[2] == (
        "docker",
        "inspect",
        "--format",
        "{{json .State}}",
        "faren-sb-run_silent_oom",
    )
    assert commands[3] == ("docker", "rm", "-f", "faren-sb-run_silent_oom")
    assert len(captured_run_dir) == 1
    assert not captured_run_dir[0].exists()
    assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_timeout_kills_container_and_client_process_and_cleans_up(
    tmp_path: Path,
) -> None:
    """Timeout runs docker kill, reaps client proc, runs docker rm -f, and deletes run_dir."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)
    commands: list[tuple[str, ...]] = []
    stalled_run_proc: list[_FakeSubprocess] = []
    captured_run_dir: list[Path] = []

    async def _timeout_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        commands.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            logs_host = _extract_mount_host_path(argv, "/out/logs.jsonl")
            captured_run_dir.append(logs_host.parent)
            logs_host.write_text(
                json.dumps({"level": "info", "message": "started-before-timeout"}) + "\n",
                encoding="utf-8",
            )
            proc = _FakeSubprocess(hang=True)
            stalled_run_proc.append(proc)
            return proc
        if argv[1] == "kill":
            return _FakeSubprocess(returncode=0)
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        exec_fn=_timeout_exec,
    )
    res = await runner.run(_make_code_request(bundle, run_id="run_timeout_001", timeout_s=0.05))

    assert res.status == "timeout"
    assert res.exit_code == 137
    assert res.oom_killed is False
    assert res.records == []
    assert res.logs == [SandboxLogEntry(level="info", message="started-before-timeout")]
    assert "timed out" in res.stderr_tail.lower()
    assert len(stalled_run_proc) == 1
    assert stalled_run_proc[0].terminated or stalled_run_proc[0].killed
    assert stalled_run_proc[0].waited is True
    assert ("docker", "kill", "faren-sb-run_timeout_001") in commands
    assert ("docker", "rm", "-f", "faren-sb-run_timeout_001") in commands
    assert len(captured_run_dir) == 1
    assert not captured_run_dir[0].exists()
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # If docker kill fails (container never started) and client ignores SIGTERM, SIGKILL reaps it.
    stubborn_procs: list[_FakeSubprocess] = []

    async def _stubborn_timeout_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            proc = _FakeSubprocess(hang=True, ignore_terminate=True)
            stubborn_procs.append(proc)
            return proc
        if argv[1] == "kill":
            return _FakeSubprocess(returncode=1, stderr=b"Error: No such container\n")
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=1, stderr=b"Error: No such container\n")
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    stubborn_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.05,
        create_race_retry_delays=(),
        exec_fn=_stubborn_timeout_exec,
    )
    stubborn_res = await stubborn_runner.run(
        _make_code_request(bundle, run_id="run_timeout_stubborn", timeout_s=0.03)
    )
    assert stubborn_res.status == "timeout"
    assert stubborn_res.exit_code == 137
    assert stubborn_res.oom_killed is False
    assert len(stubborn_procs) == 1
    assert stubborn_procs[0].terminated is True
    assert stubborn_procs[0].killed is True
    assert stubborn_procs[0].waited is True
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Caller cancel kills client proc, runs shielded docker rm -f, and deletes run_dir.
    cancel_commands: list[tuple[str, ...]] = []
    run_started = asyncio.Event()
    cancelled_proc: list[_FakeSubprocess] = []

    async def _cancel_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        cancel_commands.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            proc = _FakeSubprocess(hang=True, on_start=run_started.set)
            cancelled_proc.append(proc)
            return proc
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0, stdout=f"{argv[3]}\n".encode())
        raise AssertionError(f"Unexpected docker command during cancel: {argv!r}")

    cancel_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        exec_fn=_cancel_exec,
    )
    task = asyncio.create_task(
        cancel_runner.run(_make_code_request(bundle, run_id="run_cancel_001", timeout_s=5.0))
    )
    await asyncio.wait_for(run_started.wait(), timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(cancelled_proc) == 1
    assert cancelled_proc[0].killed or cancelled_proc[0].terminated
    assert ("docker", "rm", "-f", "faren-sb-run_cancel_001") in cancel_commands
    assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_reaps_late_created_container_after_create_phase_timeout(
    tmp_path: Path,
) -> None:
    """Create-phase timeout/cancel retries ``rm -f`` until late-created orphan is reaped."""
    assert DEFAULT_CREATE_RACE_RETRY_DELAYS == (0.5, 1.0, 1.5, 2.0)

    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)

    # Constructor validation for create_race_retry_delays.
    for bad_delays in (
        cast(Any, [0.1, 0.2]),
        cast(Any, 0.5),
        cast(Any, "0.5"),
        (-0.1,),
        (0.1, -1.0),
        (float("nan"),),
        (float("inf"),),
        (float("-inf"),),
        cast(Any, (True,)),
        cast(Any, ("0.1",)),
    ):
        with pytest.raises(SandboxConfigurationError, match="create_race_retry_delays"):
            DockerSandboxRunner(config, lambda _b: reader, create_race_retry_delays=bad_delays)

    # Empty tuple and 0.0 delay are accepted.
    DockerSandboxRunner(config, lambda _b: reader, create_race_retry_delays=())
    DockerSandboxRunner(config, lambda _b: reader, create_race_retry_delays=(0.0,))

    # 1. Docker < 25 style: kill and 1st rm -f return rc=1 "No such container"; 2nd rm -f succeeds
    #    -> retries once, stops immediately upon success with 0 extra retries.
    rm_calls_v24: list[tuple[str, ...]] = []

    async def _late_create_v24_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True)
        if argv[1] == "kill":
            return _FakeSubprocess(
                returncode=1,
                stderr=b"Error response from daemon: No such container: faren-sb-run_race_v24\n",
            )
        if argv[1:3] == ("rm", "-f"):
            rm_calls_v24.append(argv)
            if len(rm_calls_v24) == 1:
                return _FakeSubprocess(
                    returncode=1,
                    stderr=b"Error response from daemon: No such container\n",
                )
            return _FakeSubprocess(returncode=0, stdout=f"{argv[3]}\n".encode())
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    race_runner_v24 = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        create_race_retry_delays=(0.01, 0.01, 0.01),
        exec_fn=_late_create_v24_exec,
    )
    res_v24 = await race_runner_v24.run(
        _make_code_request(bundle, run_id="run_race_v24", timeout_s=0.03)
    )
    assert res_v24.status == "timeout"
    assert res_v24.exit_code == 137
    assert res_v24.oom_killed is False
    assert res_v24.records == []
    assert rm_calls_v24 == [
        ("docker", "rm", "-f", "faren-sb-run_race_v24"),
        ("docker", "rm", "-f", "faren-sb-run_race_v24"),
    ]
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 2. Docker >= 25 (e.g. Docker 29.10.1): kill returns rc=1 "No such container", 1st rm -f
    #    returns rc=0 with empty stdout (silent NotFound), 2nd rm -f echoes container name -> stops.
    rm_calls_v29: list[tuple[str, ...]] = []

    async def _late_create_v29_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True)
        if argv[1] == "kill":
            return _FakeSubprocess(
                returncode=1,
                stderr=(
                    b"Error response from daemon: cannot kill container: "
                    b"faren-sb-run_race_v29: No such container: faren-sb-run_race_v29\n"
                ),
            )
        if argv[1:3] == ("rm", "-f"):
            rm_calls_v29.append(argv)
            if len(rm_calls_v29) == 1:
                return _FakeSubprocess(returncode=0, stdout=b"", stderr=b"")
            return _FakeSubprocess(returncode=0, stdout=f"{argv[3]}\n".encode())
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    race_runner_v29 = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        create_race_retry_delays=(0.01, 0.01, 0.01),
        exec_fn=_late_create_v29_exec,
    )
    res_v29 = await race_runner_v29.run(
        _make_code_request(bundle, run_id="run_race_v29", timeout_s=0.03)
    )
    assert res_v29.status == "timeout"
    assert res_v29.exit_code == 137
    assert res_v29.oom_killed is False
    assert rm_calls_v29 == [
        ("docker", "rm", "-f", "faren-sb-run_race_v29"),
        ("docker", "rm", "-f", "faren-sb-run_race_v29"),
    ]
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 3. Normal running-container timeout where `docker kill` succeeds (rc=0) does ZERO retry
    #    sleeps even with a large retry delay configured.
    rm_calls_normal: list[tuple[str, ...]] = []

    async def _normal_timeout_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True)
        if argv[1] == "kill":
            return _FakeSubprocess(returncode=0, stdout=f"{argv[2]}\n".encode())
        if argv[1:3] == ("rm", "-f"):
            rm_calls_normal.append(argv)
            return _FakeSubprocess(returncode=0, stdout=b"")
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    normal_timeout_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        create_race_retry_delays=(10.0,),
        exec_fn=_normal_timeout_exec,
    )
    t_normal = time.monotonic()
    res_normal = await normal_timeout_runner.run(
        _make_code_request(bundle, run_id="run_normal_to", timeout_s=0.03)
    )
    assert time.monotonic() - t_normal < 1.0
    assert res_normal.status == "timeout"
    assert rm_calls_normal == [("docker", "rm", "-f", "faren-sb-run_normal_to")]
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 4. Daemon error during retry stops immediately without running remaining retry delays.
    rm_calls_daemon_err: list[tuple[str, ...]] = []

    async def _daemon_err_during_retry_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True)
        if argv[1] == "kill":
            return _FakeSubprocess(
                returncode=1,
                stderr=b"Error response from daemon: container not found\n",
            )
        if argv[1:3] == ("rm", "-f"):
            rm_calls_daemon_err.append(argv)
            if len(rm_calls_daemon_err) == 1:
                return _FakeSubprocess(
                    returncode=1,
                    stderr=b"Error response from daemon: container not found\n",
                )
            return _FakeSubprocess(
                returncode=1,
                stderr=b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock\n",
            )
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    daemon_err_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        create_race_retry_delays=(0.01, 10.0),
        exec_fn=_daemon_err_during_retry_exec,
    )
    t_daemon_err = time.monotonic()
    res_daemon_err = await daemon_err_runner.run(
        _make_code_request(bundle, run_id="run_race_daemon_err", timeout_s=0.03)
    )
    assert time.monotonic() - t_daemon_err < 1.0
    assert res_daemon_err.status == "timeout"
    assert len(rm_calls_daemon_err) == 2
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # 5. Caller cancel while create is in-flight retries rm -f and stops upon removal.
    cancel_race_started = asyncio.Event()
    rm_calls_cancel: list[tuple[str, ...]] = []

    async def _cancel_race_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True, on_start=cancel_race_started.set)
        if argv[1:3] == ("rm", "-f"):
            rm_calls_cancel.append(argv)
            if len(rm_calls_cancel) == 1:
                return _FakeSubprocess(returncode=0, stdout=b"", stderr=b"")
            return _FakeSubprocess(returncode=0, stdout=f"{argv[3]}\n".encode())
        raise AssertionError(f"Unexpected docker command during cancel race: {argv!r}")

    cancel_race_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        create_race_retry_delays=(0.01, 10.0),
        exec_fn=_cancel_race_exec,
    )
    cancel_task = asyncio.create_task(
        cancel_race_runner.run(_make_code_request(bundle, run_id="run_cancel_race", timeout_s=5.0))
    )
    await asyncio.wait_for(cancel_race_started.wait(), timeout=1.0)
    t_cancel = time.monotonic()
    cancel_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancel_task
    assert time.monotonic() - t_cancel < 1.0
    assert rm_calls_cancel == [
        ("docker", "rm", "-f", "faren-sb-run_cancel_race"),
        ("docker", "rm", "-f", "faren-sb-run_cancel_race"),
    ]
    assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_caps_stdout_stderr_capture_at_max_stdio_bytes(tmp_path: Path) -> None:
    """512 KiB stdout/stderr flood is fully drained while keeping captured bytes bounded."""
    # Direct unit test of read_bounded_stream cap + full drain.
    flood_chunks = [b"X" * 8_192 for _ in range(64)]  # 512 KiB
    flood_chunks.append(b"END_MARKER_64K")
    direct_stream = _FakeStreamReader(list(flood_chunks))
    captured_direct = await read_bounded_stream(direct_stream, max_bytes=4_096)
    assert direct_stream.eof_reached is True
    assert direct_stream.bytes_drained == 64 * 8_192 + len(b"END_MARKER_64K")
    assert len(captured_direct) == 4_096
    assert captured_direct.endswith(b"END_MARKER_64K")

    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir, max_stdio_bytes=2_048)

    stdout_chunks = [b"O" * 8_192 for _ in range(64)]  # 512 KiB stdout flood
    stderr_chunks = [b"E" * 8_192 for _ in range(64)] + [b"STDERR_TAIL_MARKER"]  # >512 KiB stderr
    run_procs: list[_FakeSubprocess] = []

    async def _flood_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            out_host.write_text('[{"id": "flood-ok"}]', encoding="utf-8")
            proc = _FakeSubprocess(
                returncode=0,
                stdout=list(stdout_chunks),
                stderr=list(stderr_chunks),
            )
            run_procs.append(proc)
            return proc
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        max_stderr_tail_chars=4_096,
        exec_fn=_flood_exec,
    )
    res = await runner.run(_make_code_request(bundle, run_id="run_flood_001"))

    assert res.status == "ok"
    assert res.records == [{"id": "flood-ok"}]
    assert len(run_procs) == 1
    assert run_procs[0].stdout.eof_reached is True
    assert run_procs[0].stdout.bytes_drained == 512 * 1_024
    assert run_procs[0].stderr.eof_reached is True
    assert run_procs[0].stderr.bytes_drained == 512 * 1_024 + len(b"STDERR_TAIL_MARKER")
    # Capped strictly at config.max_stdio_bytes (2048), not 512 KiB.
    assert len(res.stderr_tail) <= 2_048
    assert res.stderr_tail.endswith("STDERR_TAIL_MARKER")
    assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_launches_verified_image_id_not_tag(tmp_path: Path) -> None:
    """docker run receives verified sha256:... Image ID (never tag) and re-validates output."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(
        image_ref="faren-sandbox:latest",
        expected_image_id=_VALID_IMAGE_ID,
        run_base_dir=run_base_dir,
    )
    observed_calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []
    ticks = iter([250.0, 250.42])

    async def _happy_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        observed_calls.append((argv, dict(kwargs)))
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            logs_host = _extract_mount_host_path(argv, "/out/logs.jsonl")
            out_host.write_text('[{"id": "rec-verified", "title": "Grant"}]', encoding="utf-8")
            logs_host.write_text(
                json.dumps({"level": "info", "message": "extracted 1 record"}) + "\n",
                encoding="utf-8",
            )
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        clock=lambda: next(ticks),
        exec_fn=_happy_exec,
    )
    res = await runner.run(_make_code_request(bundle, run_id="run_verified_img"))

    assert res.status == "ok"
    assert res.exit_code == 0
    assert res.oom_killed is False
    assert res.duration_s == pytest.approx(0.42)
    assert res.records == [{"id": "rec-verified", "title": "Grant"}]
    assert res.logs == [SandboxLogEntry(level="info", message="extracted 1 record")]
    assert res.stderr_tail == ""

    assert len(observed_calls) == 4
    # Every subprocess call closes stdin with DEVNULL and captures stdout/stderr via PIPE.
    for _argv, call_kwargs in observed_calls:
        assert call_kwargs.get("stdin") == asyncio.subprocess.DEVNULL
        assert call_kwargs.get("stdout") == asyncio.subprocess.PIPE
        assert call_kwargs.get("stderr") == asyncio.subprocess.PIPE

    inspect_img_argv, run_argv, inspect_state_argv, rm_argv = [c[0] for c in observed_calls]
    assert inspect_img_argv == (
        "docker",
        "image",
        "inspect",
        "--format",
        "{{.Id}}",
        # The pinned ID, not the shared tag: another install may have moved ``latest``.
        _VALID_IMAGE_ID,
    )
    assert run_argv[-1] == _VALID_IMAGE_ID
    assert "faren-sandbox:latest" not in run_argv
    assert "--pull=never" in run_argv
    assert "--rm" not in run_argv
    assert inspect_state_argv == (
        "docker",
        "inspect",
        "--format",
        "{{json .State}}",
        "faren-sb-run_verified_img",
    )
    assert rm_argv == ("docker", "rm", "-f", "faren-sb-run_verified_img")
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Host output reader independently enforces max_output_bytes & max_records on ExitCode=0.
    async def _oversized_host_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            out_host.write_text('[{"id": "big", "payload": "' + "x" * 200 + '"}]', encoding="utf-8")
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    oversized_runner = DockerSandboxRunner(config, lambda _b: reader, exec_fn=_oversized_host_exec)
    oversized_res = await oversized_runner.run(
        _make_code_request(bundle, run_id="run_host_oversized", max_output_bytes=64)
    )
    assert oversized_res.status == "oversized_output"
    assert oversized_res.records == []
    assert oversized_res.oom_killed is False
    assert "max_output_bytes" in oversized_res.stderr_tail
    assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_semaphore_limits_concurrent_runs_to_two_and_starts_timeout_after_acquire(  # noqa: E501
    tmp_path: Path,
) -> None:
    """A-R4: Default Semaphore(2) caps concurrent runs/staging and starts timeout after acquire."""
    assert DEFAULT_MAX_CONCURRENT_SANDBOXES == 2

    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)

    active_runs = 0
    max_active_runs = 0
    max_staged_dirs_seen = 0
    staged_events: list[tuple[str, float]] = []
    run_starts: dict[str, float] = {}
    run_ends: dict[str, float] = {}
    t_origin = time.monotonic()

    def _tracking_reader_factory(b: SnapshotBundle) -> SnapshotReader:
        _ = b
        staged_events.append(("reader_called", time.monotonic() - t_origin))
        return reader

    async def _timed_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        nonlocal active_runs, max_active_runs, max_staged_dirs_seen
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            name_idx = argv.index("--name") + 1
            cname = argv[name_idx]
            active_runs += 1
            max_active_runs = max(max_active_runs, active_runs)
            staged_count = len(list(run_base_dir.glob("faren-sb-*")))
            max_staged_dirs_seen = max(max_staged_dirs_seen, staged_count)
            run_starts[cname] = time.monotonic() - t_origin

            out_host = _extract_mount_host_path(argv, "/out/output.json")
            out_host.write_text(json.dumps([{"container": cname}]), encoding="utf-8")
            proc = _FakeSubprocess(returncode=0, hang=True)
            loop = asyncio.get_running_loop()

            def _complete(p: _FakeSubprocess = proc, c: str = cname) -> None:
                nonlocal active_runs
                run_ends[c] = time.monotonic() - t_origin
                active_runs -= 1
                p.finish(0)

            loop.call_later(0.10, _complete)
            return proc
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    # Default semaphore (semaphore=None) enforces DEFAULT_MAX_CONCURRENT_SANDBOXES == 2.
    runner = DockerSandboxRunner(
        config,
        _tracking_reader_factory,
        exec_fn=_timed_exec,
    )

    t0 = time.monotonic()
    results = await asyncio.gather(
        runner.run(_make_code_request(bundle, run_id="run_sem_1", timeout_s=0.15)),
        runner.run(_make_code_request(bundle, run_id="run_sem_2", timeout_s=0.15)),
        runner.run(_make_code_request(bundle, run_id="run_sem_3", timeout_s=0.15)),
    )
    total_elapsed = time.monotonic() - t0

    assert max_active_runs == 2
    assert max_staged_dirs_seen <= 2
    # All 3 runs succeed (including the queued 3rd run whose wall-clock wait + run > 0.15s).
    assert [r.status for r in results] == ["ok", "ok", "ok"]
    assert total_elapsed >= 0.18
    # The 3rd reader_factory / staging call happened only after at least one initial run finished.
    assert len(staged_events) == 3
    first_finish = min(run_ends.values())
    assert staged_events[2][1] >= first_finish
    assert list(run_base_dir.glob("faren-sb-*")) == []

    # Semaphore slot is always released after timeout and cancellation so subsequent runs proceed.
    sem_one = asyncio.Semaphore(1)
    cancel_started = asyncio.Event()

    async def _timeout_then_ok_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            name = argv[argv.index("--name") + 1]
            if name.endswith("hang_timeout"):
                return _FakeSubprocess(hang=True)
            if name.endswith("hang_cancel"):
                return _FakeSubprocess(hang=True, on_start=cancel_started.set)
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            out_host.write_text('[{"recovered": true}]', encoding="utf-8")
            return _FakeSubprocess(returncode=0)
        if argv[1] == "inspect":
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1] in ("kill", "rm"):
            return _FakeSubprocess(returncode=0, stdout=f"{argv[-1]}\n".encode())
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    recovery_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        semaphore=sem_one,
        cli_timeout_s=0.2,
        exec_fn=_timeout_then_ok_exec,
    )
    timeout_res = await recovery_runner.run(
        _make_code_request(bundle, run_id="run_hang_timeout", timeout_s=0.04)
    )
    assert timeout_res.status == "timeout"

    cancel_task = asyncio.create_task(
        recovery_runner.run(_make_code_request(bundle, run_id="run_hang_cancel", timeout_s=5.0))
    )
    await asyncio.wait_for(cancel_started.wait(), timeout=1.0)
    cancel_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancel_task

    after_res = await asyncio.wait_for(
        recovery_runner.run(_make_code_request(bundle, run_id="run_after_recovery", timeout_s=1.0)),
        timeout=1.0,
    )
    assert after_res.status == "ok"
    assert after_res.records == [{"recovered": True}]
    assert list(run_base_dir.glob("faren-sb-*")) == []


async def test_docker_runner_reap_orphans_is_scoped_by_instance_label_sweeps_stale_dirs_and_respects_cli_timeout(  # noqa: E501
    tmp_path: Path,
) -> None:
    """Instance-scoped orphan reaping, stale run_dir sweep, small stdio floor, and A-R3 bounds."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    base_a = tmp_path / "instance-a"
    base_b = tmp_path / "instance-b"
    config_a = DockerSandboxConfig(run_base_dir=base_a, max_stdio_bytes=32)
    config_b = DockerSandboxConfig(run_base_dir=base_b)
    assert config_a.instance_id != config_b.instance_id

    # Pre-seed stale run_dirs, unrelated entries, symlinks, and instance B dirs.
    base_a.mkdir()
    base_b.mkdir()
    stale_a1 = base_a / "faren-sb-orphan_1-xyz"
    stale_a2 = base_a / "faren-sb-orphan_2-abc"
    stale_a1.mkdir()
    (stale_a1 / "output.json").write_text("stale", encoding="utf-8")
    stale_a2.mkdir()
    unrelated_dir = base_a / "keep-unrelated"
    unrelated_dir.mkdir()
    unrelated_file = base_a / "faren-sb-not-a-dir.txt"
    unrelated_file.write_text("file", encoding="utf-8")
    external_target = tmp_path / "external_keep"
    external_target.mkdir()
    (external_target / "sentinel.txt").write_text("intact", encoding="utf-8")
    symlink_orphan = base_a / "faren-sb-symlink-trap"
    symlink_orphan.symlink_to(external_target)

    stale_b = base_b / "faren-sb-instance-b-keep"
    stale_b.mkdir()

    # Fake container store scoped by instance label (instance A has 3 orphans > 32B stdio cap
    # plus 1 active hex ID; instance B has 1 container that MUST survive).
    active_hex_id = "deadbeefcafe0004"
    container_names_by_id: dict[str, str] = {
        "a1b2c3d4e5f60001": "/faren-sb-orphan_1",
        "a1b2c3d4e5f60002": "/faren-sb-orphan_2",
        "a1b2c3d4e5f60003": "/faren-sb-orphan_3",
        active_hex_id: "/faren-sb-run_active_during_reap",
        "b9b8b7b6b5b49999": "/faren-sb-instance_b_other",
    }
    containers_by_instance: dict[str, list[str]] = {
        config_a.instance_id: [
            "a1b2c3d4e5f60001",
            "a1b2c3d4e5f60002",
            "a1b2c3d4e5f60003",
            active_hex_id,
        ],
        config_b.instance_id: ["b9b8b7b6b5b49999"],
    }
    recorded_cmds: list[tuple[str, ...]] = []
    active_run_started = asyncio.Event()
    active_proc_holder: list[_FakeSubprocess] = []
    active_run_dir_holder: list[Path] = []

    async def _scoped_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        recorded_cmds.append(argv)
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            out_host.write_text('[{"active": "survived"}]', encoding="utf-8")
            active_run_dir_holder.append(out_host.parent)
            proc = _FakeSubprocess(returncode=0, hang=True, on_start=active_run_started.set)
            active_proc_holder.append(proc)
            return proc
        if argv[1] == "inspect":
            fmt = argv[argv.index("--format") + 1]
            target = argv[-1]
            if fmt == "{{.Name}}":
                resolved = container_names_by_id.get(target)
                if resolved is None:
                    return _FakeSubprocess(returncode=1, stderr=b"Error: No such object\n")
                return _FakeSubprocess(returncode=0, stdout=f"{resolved}\n".encode())
            state = {"Status": "exited", "ExitCode": 0, "OOMKilled": False, "Error": ""}
            return _FakeSubprocess(returncode=0, stdout=json.dumps(state).encode())
        if argv[1] == "ps":
            assert argv == (
                "docker",
                "ps",
                "-aq",
                "--filter",
                f"label={SANDBOX_LABEL_KEY}=1",
                "--filter",
                f"label={SANDBOX_INSTANCE_LABEL_KEY}={config_a.instance_id}",
            )
            listed = list(containers_by_instance[config_a.instance_id])
            return _FakeSubprocess(returncode=0, stdout=("\n".join(listed) + "\n").encode("utf-8"))
        if argv[1:3] == ("rm", "-f"):
            target = argv[3]
            for ids in containers_by_instance.values():
                if target in ids:
                    ids.remove(target)
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner_a = DockerSandboxRunner(config_a, lambda _b: reader, exec_fn=_scoped_exec)
    active_task = asyncio.create_task(
        runner_a.run(_make_code_request(bundle, run_id="run_active_during_reap", timeout_s=5.0))
    )
    try:
        await asyncio.wait_for(active_run_started.wait(), timeout=1.0)
        assert len(active_run_dir_holder) == 1
        active_dir = active_run_dir_holder[0]
        assert active_dir.is_dir()

        report = await runner_a.reap_orphans()
        assert isinstance(report, ReapReport)
        with pytest.raises(FrozenInstanceError):
            report.containers_removed = 99  # type: ignore[misc]

        # All 3 orphan hex IDs (> 32B max_stdio_bytes!) removed; active hex ID & instance B kept.
        assert report == ReapReport(
            containers_removed=3,
            run_dirs_removed=2,
            docker_available=True,
        )
        assert containers_by_instance[config_a.instance_id] == [active_hex_id]
        assert containers_by_instance[config_b.instance_id] == ["b9b8b7b6b5b49999"]
        assert ("docker", "inspect", "--format", "{{.Name}}", active_hex_id) in recorded_cmds
        assert ("docker", "rm", "-f", active_hex_id) not in recorded_cmds
        assert ("docker", "rm", "-f", "faren-sb-run_active_during_reap") not in recorded_cmds
        assert ("docker", "rm", "-f", "a1b2c3d4e5f60001") in recorded_cmds
        assert ("docker", "rm", "-f", "a1b2c3d4e5f60002") in recorded_cmds
        assert ("docker", "rm", "-f", "a1b2c3d4e5f60003") in recorded_cmds
        assert not stale_a1.exists()
        assert not stale_a2.exists()
        assert active_dir.is_dir()
        assert unrelated_dir.is_dir()
        assert unrelated_file.is_file()
        assert symlink_orphan.is_symlink()
        assert (external_target / "sentinel.txt").read_text(encoding="utf-8") == "intact"
        assert stale_b.is_dir()

        # Active run completes cleanly after reap_orphans(), also proving control-plane
        # docker inspect JSON (> 32B max_stdio_bytes) is never truncated by small stdio caps.
        active_proc_holder[0].finish(0)
        active_res = await asyncio.wait_for(active_task, timeout=1.0)
        assert active_res.status == "ok"
        assert active_res.records == [{"active": "survived"}]
    finally:
        if not active_task.done():
            active_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active_task

    # Empty `docker ps` + absent run_base_dir -> no rm -f, no dir created, docker_available=True.
    empty_base = tmp_path / "never-created-base"
    empty_cmds: list[tuple[str, ...]] = []

    async def _empty_ps_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        empty_cmds.append(argv)
        if argv[1] == "ps":
            return _FakeSubprocess(returncode=0, stdout=b"")
        raise AssertionError(f"docker rm must not run when ps returns empty: {argv!r}")

    empty_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=empty_base),
        lambda _b: reader,
        exec_fn=_empty_ps_exec,
    )
    empty_report = await empty_runner.reap_orphans()
    assert empty_report == ReapReport(
        containers_removed=0,
        run_dirs_removed=0,
        docker_available=True,
    )
    assert len(empty_cmds) == 1
    assert not empty_base.exists()

    # Daemon down -> never raises, docker_available=False, still sweeps stale faren-sb-* dirs!
    down_base = tmp_path / "daemon-down-base"
    down_base.mkdir()
    down_stale = down_base / "faren-sb-leftover-1"
    down_stale.mkdir()

    async def _daemon_down_ps_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1] == "ps":
            return _FakeSubprocess(
                returncode=1,
                stderr=b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock\n",
            )
        raise AssertionError(f"Unexpected command when daemon down: {argv!r}")

    down_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=down_base),
        lambda _b: reader,
        exec_fn=_daemon_down_ps_exec,
    )
    down_report = await down_runner.reap_orphans()
    assert down_report == ReapReport(
        containers_removed=0,
        run_dirs_removed=1,
        docker_available=False,
    )
    assert not down_stale.exists()

    # Hanging `docker ps` -> returns docker_available=False within cli_timeout_s, kills child,
    # and still sweeps stale faren-sb-* dirs (A-R3).
    hang_base = tmp_path / "daemon-hang-base"
    hang_base.mkdir()
    hang_stale = hang_base / "faren-sb-leftover-hang"
    hang_stale.mkdir()
    stalled_ps_proc = _FakeSubprocess(hang=True)

    async def _hanging_ps_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1] == "ps":
            return stalled_ps_proc
        raise AssertionError(f"Unexpected command on hanging ps: {argv!r}")

    hang_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=hang_base),
        lambda _b: reader,
        cli_timeout_s=0.05,
        exec_fn=_hanging_ps_exec,
    )
    t_hang = time.monotonic()
    hang_report = await hang_runner.reap_orphans()
    elapsed_hang = time.monotonic() - t_hang
    assert elapsed_hang < 1.0
    assert hang_report == ReapReport(
        containers_removed=0,
        run_dirs_removed=1,
        docker_available=False,
    )
    assert stalled_ps_proc.killed is True
    assert stalled_ps_proc.waited is True
    assert not hang_stale.exists()

    # Missing docker binary (FileNotFoundError) -> docker_available=False, still sweeps stale dirs.
    missing_base = tmp_path / "missing-bin-base"
    missing_base.mkdir()
    missing_stale = missing_base / "faren-sb-leftover-nobin"
    missing_stale.mkdir()

    async def _missing_bin_ps_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = (argv, kwargs)
        raise FileNotFoundError("docker not found")

    missing_bin_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=missing_base, docker_bin="/nonexistent/docker"),
        lambda _b: reader,
        exec_fn=_missing_bin_ps_exec,
    )
    missing_report = await missing_bin_runner.reap_orphans()
    assert missing_report == ReapReport(
        containers_removed=0,
        run_dirs_removed=1,
        docker_available=False,
    )
    assert not missing_stale.exists()

    # Stalled `docker rm -f` mid-reap aborts cleanly within cli_timeout_s, kills child, and sweeps.
    rm_hang_base = tmp_path / "rm-hang-base"
    rm_hang_base.mkdir()
    rm_hang_stale = rm_hang_base / "faren-sb-leftover-rm-hang"
    rm_hang_stale.mkdir()
    stalled_reap_rm = _FakeSubprocess(hang=True)
    rm_hang_targets: list[str] = []

    async def _stalled_rm_reap_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1] == "ps":
            return _FakeSubprocess(
                returncode=0,
                stdout=b"orphan_ok_1\norphan_hang_2\norphan_skipped_3\n",
            )
        if argv[1:3] == ("rm", "-f"):
            target = argv[3]
            rm_hang_targets.append(target)
            if target == "orphan_ok_1":
                return _FakeSubprocess(returncode=0)
            if target == "orphan_hang_2":
                return stalled_reap_rm
            raise AssertionError(f"Should stop reaping after stalled rm -f, saw {target!r}")
        raise AssertionError(f"Unexpected command: {argv!r}")

    rm_hang_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=rm_hang_base),
        lambda _b: reader,
        cli_timeout_s=0.05,
        exec_fn=_stalled_rm_reap_exec,
    )
    t_rm_hang = time.monotonic()
    rm_hang_report = await rm_hang_runner.reap_orphans()
    assert time.monotonic() - t_rm_hang < 1.0
    assert rm_hang_report == ReapReport(
        containers_removed=1,
        run_dirs_removed=1,
        docker_available=False,
    )
    assert rm_hang_targets == ["orphan_ok_1", "orphan_hang_2"]
    assert stalled_reap_rm.killed is True
    assert stalled_reap_rm.waited is True
    assert not rm_hang_stale.exists()

    # Normal startup reap (no active containers) skips `docker inspect {{.Name}}` completely.
    startup_cmds: list[tuple[str, ...]] = []

    async def _startup_reap_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        startup_cmds.append(argv)
        if argv[1] == "ps":
            return _FakeSubprocess(returncode=0, stdout=b"startup_orphan_01\n")
        if argv[1:3] == ("rm", "-f"):
            return _FakeSubprocess(returncode=0)
        raise AssertionError(f"Startup reap with no active runs must not run inspect: {argv!r}")

    startup_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=tmp_path / "startup-only-base"),
        lambda _b: reader,
        exec_fn=_startup_reap_exec,
    )
    startup_report = await startup_runner.reap_orphans()
    assert startup_report == ReapReport(
        containers_removed=1,
        run_dirs_removed=0,
        docker_available=True,
    )
    assert [cmd[1] for cmd in startup_cmds] == ["ps", "rm"]

    # Stalled `docker inspect --format {{.Name}}` during active run fails safe within cli_timeout_s.
    name_hang_base = tmp_path / "name-inspect-hang-base"
    name_hang_started = asyncio.Event()
    stalled_name_inspect = _FakeSubprocess(hang=True)

    async def _stalled_name_inspect_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True, on_start=name_hang_started.set)
        if argv[1] == "ps":
            return _FakeSubprocess(returncode=0, stdout=b"cafebabe12345678\n")
        if argv[1] == "inspect":
            return stalled_name_inspect
        if argv[1:3] == ("rm", "-f"):
            if argv[3] == "cafebabe12345678":
                raise AssertionError("Must not rm -f candidate when {{.Name}} inspect timed out")
            return _FakeSubprocess(returncode=0, stdout=f"{argv[3]}\n".encode())
        raise AssertionError(f"Unexpected command: {argv!r}")

    name_hang_runner = DockerSandboxRunner(
        DockerSandboxConfig(run_base_dir=name_hang_base),
        lambda _b: reader,
        cli_timeout_s=0.05,
        exec_fn=_stalled_name_inspect_exec,
    )
    name_hang_task = asyncio.create_task(
        name_hang_runner.run(
            _make_code_request(bundle, run_id="run_active_name_hang", timeout_s=5.0)
        )
    )
    try:
        await asyncio.wait_for(name_hang_started.wait(), timeout=1.0)
        t_name_hang = time.monotonic()
        name_hang_report = await name_hang_runner.reap_orphans()
        assert time.monotonic() - t_name_hang < 1.0
        assert name_hang_report == ReapReport(
            containers_removed=0,
            run_dirs_removed=0,
            docker_available=False,
        )
        assert stalled_name_inspect.killed is True
        assert stalled_name_inspect.waited is True
    finally:
        name_hang_task.cancel()
        await asyncio.gather(name_hang_task, return_exceptions=True)


async def test_docker_runner_close_force_removes_active_containers(tmp_path: Path) -> None:
    """close() force-removes every active container, cleans run_dirs, and drains pending cleanup."""
    bundle, reader, _html, _xhr = _make_nested_bundle_and_reader()
    run_base_dir = tmp_path / "sandbox-runs"
    config = DockerSandboxConfig(run_base_dir=run_base_dir)

    rm_calls: list[tuple[str, ...]] = []
    started_names: list[str] = []
    both_started = asyncio.Event()
    captured_dirs: list[Path] = []

    async def _active_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            cname = argv[argv.index("--name") + 1]
            out_host = _extract_mount_host_path(argv, "/out/output.json")
            captured_dirs.append(out_host.parent)
            started_names.append(cname)
            if len(started_names) == 2:
                both_started.set()
            return _FakeSubprocess(hang=True)
        if argv[1:3] == ("rm", "-f"):
            rm_calls.append(argv)
            return _FakeSubprocess(returncode=0, stdout=f"{argv[3]}\n".encode())
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.2,
        exec_fn=_active_exec,
    )
    task_1 = asyncio.create_task(
        runner.run(_make_code_request(bundle, run_id="run_close_1", timeout_s=5.0))
    )
    task_2 = asyncio.create_task(
        runner.run(_make_code_request(bundle, run_id="run_close_2", timeout_s=5.0))
    )
    try:
        await asyncio.wait_for(both_started.wait(), timeout=1.0)
        assert len(captured_dirs) == 2
        assert all(d.is_dir() for d in captured_dirs)

        await runner.close()

        assert ("docker", "rm", "-f", "faren-sb-run_close_1") in rm_calls
        assert ("docker", "rm", "-f", "faren-sb-run_close_2") in rm_calls
        assert all(not d.exists() for d in captured_dirs)

        # Second close() is an idempotent no-op with zero extra rm calls.
        rm_count_after_first_close = len(rm_calls)
        await runner.close()
        assert len(rm_calls) == rm_count_after_first_close
    finally:
        for task in (task_1, task_2):
            task.cancel()
        await asyncio.gather(task_1, task_2, return_exceptions=True)

    # close() also stays bounded within cli_timeout_s when rm -f hangs (A-R3).
    stalled_rm_proc = _FakeSubprocess(hang=True)
    hang_started = asyncio.Event()

    async def _stalled_close_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True, on_start=hang_started.set)
        if argv[1:3] == ("rm", "-f"):
            return stalled_rm_proc
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    stalled_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.05,
        exec_fn=_stalled_close_exec,
    )
    stalled_task = asyncio.create_task(
        stalled_runner.run(_make_code_request(bundle, run_id="run_close_hang", timeout_s=5.0))
    )
    try:
        await asyncio.wait_for(hang_started.wait(), timeout=1.0)
        t0 = time.monotonic()
        await stalled_runner.close()
        assert time.monotonic() - t0 < 1.0
        assert stalled_rm_proc.killed is True
        assert stalled_rm_proc.waited is True
        assert list(run_base_dir.glob("faren-sb-*")) == []
    finally:
        stalled_task.cancel()
        await asyncio.gather(stalled_task, return_exceptions=True)

    # close() also awaits in-flight background cleanup tasks cleanly before returning.
    bg_cleanup_finished = False
    bg_rm_started = asyncio.Event()
    bg_run_started = asyncio.Event()

    async def _bg_cleanup_exec(*argv: str, **kwargs: Any) -> _FakeSubprocess:
        _ = kwargs
        if argv[1:3] == ("image", "inspect"):
            return _FakeSubprocess(returncode=0, stdout=f"{_VALID_IMAGE_ID}\n".encode())
        if argv[1] == "run":
            return _FakeSubprocess(hang=True, on_start=bg_run_started.set)
        if argv[1:3] == ("rm", "-f"):
            bg_rm_proc = _FakeSubprocess(
                returncode=0,
                stdout=f"{argv[3]}\n".encode(),
                hang=True,
                on_start=bg_rm_started.set,
            )
            loop = asyncio.get_running_loop()

            def _finish_rm(p: _FakeSubprocess = bg_rm_proc) -> None:
                nonlocal bg_cleanup_finished
                bg_cleanup_finished = True
                p.finish(0)

            loop.call_later(0.05, _finish_rm)
            return bg_rm_proc
        raise AssertionError(f"Unexpected docker command: {argv!r}")

    bg_runner = DockerSandboxRunner(
        config,
        lambda _b: reader,
        cli_timeout_s=0.5,
        exec_fn=_bg_cleanup_exec,
    )
    bg_task = asyncio.create_task(
        bg_runner.run(_make_code_request(bundle, run_id="run_close_bg", timeout_s=5.0))
    )
    await asyncio.wait_for(bg_run_started.wait(), timeout=1.0)
    # First cancel triggers shielded cleanup_task; second cancel detaches the caller while
    # leaving cleanup_task pending in _background_cleanup_tasks.
    bg_task.cancel()
    await asyncio.wait_for(bg_rm_started.wait(), timeout=1.0)
    bg_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await bg_task
    assert bg_cleanup_finished is False

    await bg_runner.close()
    assert bg_cleanup_finished is True
    assert list(run_base_dir.glob("faren-sb-*")) == []
