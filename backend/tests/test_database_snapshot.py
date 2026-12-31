from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import database_snapshot

DATABASE_URL = (
    "postgresql+psycopg://schema_owner:super-secret@db.internal:5433/recovery?sslmode=require"
)


def test_postgres_environment_keeps_password_out_of_commands() -> None:
    environment, database_name = database_snapshot.postgres_environment(DATABASE_URL)

    assert database_name == "recovery"
    assert environment["PGHOST"] == "db.internal"
    assert environment["PGPORT"] == "5433"
    assert environment["PGUSER"] == "schema_owner"
    assert environment["PGPASSWORD"] == "super-secret"
    assert environment["PGDATABASE"] == "recovery"
    assert environment["PGSSLMODE"] == "require"


def test_create_and_verify_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_command: list[str] = []
    observed_environment: dict[str, str] = {}

    def fake_run(
        command: list[str],
        *,
        check: bool,
        env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        observed_command.extend(command)
        observed_environment.update(env)
        output_path = Path(command[command.index("--file") + 1])
        output_path.write_bytes(b"verified recovery backup")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(database_snapshot.shutil, "which", lambda _command: "/usr/bin/pg_dump")
    monkeypatch.setattr(database_snapshot.subprocess, "run", fake_run)

    snapshot_path = database_snapshot.create_snapshot(DATABASE_URL, tmp_path, keep=2)
    metadata = database_snapshot.verify_snapshot(snapshot_path)

    assert "super-secret" not in " ".join(observed_command)
    assert observed_environment["PGPASSWORD"] == "super-secret"
    assert metadata["database"] == "recovery"
    assert metadata["size_bytes"] == snapshot_path.stat().st_size
    assert metadata["sha256"] == database_snapshot.sha256_file(snapshot_path)
    assert snapshot_path.stat().st_mode & 0o777 == 0o600
    assert database_snapshot.manifest_path(snapshot_path).stat().st_mode & 0o777 == 0o600


def test_verify_snapshot_rejects_corruption(tmp_path: Path) -> None:
    snapshot_path = tmp_path / "auvora-recovery-test.dump"
    snapshot_path.write_bytes(b"original")
    database_snapshot.manifest_path(snapshot_path).write_text(
        json.dumps(
            {
                "version": 1,
                "filename": snapshot_path.name,
                "size_bytes": snapshot_path.stat().st_size,
                "sha256": database_snapshot.sha256_file(snapshot_path),
            }
        )
    )
    snapshot_path.write_bytes(b"tampered")

    with pytest.raises(RuntimeError, match="checksum"):
        database_snapshot.verify_snapshot(snapshot_path)


def test_restore_requires_exact_confirmation_and_matching_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot_path = tmp_path / "auvora-recovery-test.dump"
    snapshot_path.write_bytes(b"backup")
    database_snapshot.manifest_path(snapshot_path).write_text(
        json.dumps(
            {
                "version": 1,
                "database": "recovery",
                "filename": snapshot_path.name,
                "size_bytes": snapshot_path.stat().st_size,
                "sha256": database_snapshot.sha256_file(snapshot_path),
            }
        )
    )
    monkeypatch.setattr(database_snapshot.shutil, "which", lambda _command: "/usr/bin/pg_restore")

    with pytest.raises(RuntimeError, match="confirmation"):
        database_snapshot.restore_snapshot(DATABASE_URL, snapshot_path, "wrong", lambda: None)

    observed_command: list[str] = []
    finalized = False

    def fake_run(
        command: list[str],
        *,
        check: bool,
        env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        assert check
        assert env["PGPASSWORD"] == "super-secret"
        observed_command.extend(command)
        return subprocess.CompletedProcess(command, 0)

    def finalize() -> None:
        nonlocal finalized
        finalized = True

    monkeypatch.setattr(database_snapshot.subprocess, "run", fake_run)
    database_snapshot.restore_snapshot(DATABASE_URL, snapshot_path, "recovery", finalize)

    assert observed_command[0] == "pg_restore"
    assert "super-secret" not in " ".join(observed_command)
    assert "--clean" in observed_command
    assert "--single-transaction" in observed_command
    assert finalized


def test_restore_can_target_a_disposable_drill_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot_path = tmp_path / "auvora-recovery-test.dump"
    snapshot_path.write_bytes(b"backup")
    database_snapshot.manifest_path(snapshot_path).write_text(
        json.dumps(
            {
                "version": 1,
                "database": "recovery",
                "filename": snapshot_path.name,
                "size_bytes": snapshot_path.stat().st_size,
                "sha256": database_snapshot.sha256_file(snapshot_path),
            }
        )
    )
    drill_url = DATABASE_URL.replace("/recovery?", "/recovery_restore_drill?")
    monkeypatch.setattr(database_snapshot.shutil, "which", lambda _command: "/usr/bin/pg_restore")
    monkeypatch.setattr(
        database_snapshot.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0),
    )

    database_snapshot.restore_snapshot(
        drill_url,
        snapshot_path,
        "recovery_restore_drill",
        lambda: None,
        allow_database_mismatch=True,
    )


def test_snapshot_retention_removes_oldest_pairs(tmp_path: Path) -> None:
    snapshots = []
    for index in range(3):
        snapshot_path = tmp_path / f"auvora-recovery-000{index}.dump"
        snapshot_path.write_bytes(str(index).encode())
        database_snapshot.manifest_path(snapshot_path).write_text("{}")
        snapshots.append(snapshot_path)

    database_snapshot.prune_snapshots(tmp_path, keep=2)

    assert not snapshots[0].exists()
    assert not database_snapshot.manifest_path(snapshots[0]).exists()
    assert snapshots[1].exists()
    assert snapshots[2].exists()


def test_backup_command_requires_dedicated_database_role(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        database_snapshot,
        "get_settings",
        lambda: SimpleNamespace(backup_database_url="", schema_database_url=DATABASE_URL),
    )

    with pytest.raises(RuntimeError, match="BACKUP_DATABASE_URL"):
        database_snapshot.main(["backup", "--output-dir", str(tmp_path)])
