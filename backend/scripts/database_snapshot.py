from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import get_settings
from scripts import migrate_and_grant

SNAPSHOT_PREFIX = "auvora-recovery-"
MANIFEST_VERSION = 1


def postgres_environment(database_url: str) -> tuple[dict[str, str], str]:
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        raise RuntimeError("Database snapshots require PostgreSQL")
    if not url.database:
        raise RuntimeError("Database URL must include a database name")

    environment = dict(os.environ)
    values = {
        "PGHOST": url.host,
        "PGPORT": str(url.port) if url.port is not None else None,
        "PGUSER": url.username,
        "PGPASSWORD": url.password,
        "PGDATABASE": url.database,
        "PGSSLMODE": url.query.get("sslmode"),
    }
    environment.update({key: value for key, value in values.items() if value is not None})
    return environment, url.database


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as snapshot:
        for chunk in iter(lambda: snapshot.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_path(snapshot_path: Path) -> Path:
    return snapshot_path.with_suffix(f"{snapshot_path.suffix}.json")


def verify_snapshot(snapshot_path: Path) -> dict[str, object]:
    metadata_path = manifest_path(snapshot_path)
    if not snapshot_path.is_file() or not metadata_path.is_file():
        raise RuntimeError("Snapshot and manifest files are both required")

    metadata = json.loads(metadata_path.read_text())
    if metadata.get("version") != MANIFEST_VERSION:
        raise RuntimeError("Unsupported snapshot manifest version")
    if metadata.get("filename") != snapshot_path.name:
        raise RuntimeError("Snapshot manifest filename does not match")
    if metadata.get("size_bytes") != snapshot_path.stat().st_size:
        raise RuntimeError("Snapshot size does not match its manifest")
    if metadata.get("sha256") != sha256_file(snapshot_path):
        raise RuntimeError("Snapshot checksum verification failed")
    return metadata


def prune_snapshots(output_directory: Path, keep: int) -> None:
    if keep < 1:
        raise ValueError("keep must be at least 1")
    snapshots = sorted(
        output_directory.glob(f"{SNAPSHOT_PREFIX}*.dump"),
        key=lambda path: (path.stat().st_mtime, path.name),
        reverse=True,
    )
    for snapshot_path in snapshots[keep:]:
        snapshot_path.unlink()
        metadata_path = manifest_path(snapshot_path)
        if metadata_path.exists():
            metadata_path.unlink()


def create_snapshot(database_url: str, output_directory: Path, keep: int = 30) -> Path:
    if shutil.which("pg_dump") is None:
        raise RuntimeError("pg_dump is required to create a database snapshot")

    environment, database_name = postgres_environment(database_url)
    output_directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    snapshot_path = output_directory / f"{SNAPSHOT_PREFIX}{timestamp}.dump"
    partial_path = snapshot_path.with_suffix(".dump.partial")
    metadata_path = manifest_path(snapshot_path)
    partial_metadata_path = metadata_path.with_suffix(f"{metadata_path.suffix}.partial")
    command = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-acl",
        "--file",
        str(partial_path),
        "--dbname",
        database_name,
    ]

    try:
        subprocess.run(command, check=True, env=environment)
        if not partial_path.is_file() or partial_path.stat().st_size == 0:
            raise RuntimeError("pg_dump did not create a non-empty snapshot")
        partial_path.chmod(0o600)
        partial_path.replace(snapshot_path)
        metadata = {
            "version": MANIFEST_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database": database_name,
            "filename": snapshot_path.name,
            "size_bytes": snapshot_path.stat().st_size,
            "sha256": sha256_file(snapshot_path),
        }
        partial_metadata_path.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
        partial_metadata_path.chmod(0o600)
        partial_metadata_path.replace(metadata_path)
        verify_snapshot(snapshot_path)
        prune_snapshots(output_directory, keep)
    except Exception:
        partial_path.unlink(missing_ok=True)
        partial_metadata_path.unlink(missing_ok=True)
        snapshot_path.unlink(missing_ok=True)
        manifest_path(snapshot_path).unlink(missing_ok=True)
        raise

    return snapshot_path


def restore_snapshot(
    database_url: str,
    snapshot_path: Path,
    confirmed_database: str,
    finalize_schema: Callable[[], None],
    allow_database_mismatch: bool = False,
) -> None:
    if shutil.which("pg_restore") is None:
        raise RuntimeError("pg_restore is required to restore a database snapshot")

    metadata = verify_snapshot(snapshot_path)
    environment, database_name = postgres_environment(database_url)
    if confirmed_database != database_name:
        raise RuntimeError("Restore confirmation must exactly match the target database name")
    if metadata.get("database") != database_name and not allow_database_mismatch:
        raise RuntimeError("Snapshot database does not match the restore target")

    subprocess.run(
        [
            "pg_restore",
            "--exit-on-error",
            "--single-transaction",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-acl",
            "--dbname",
            database_name,
            str(snapshot_path),
        ],
        check=True,
        env=environment,
    )
    finalize_schema()


def parse_args(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Back up, verify, or restore Recovery PostgreSQL")
    subparsers = parser.add_subparsers(dest="command", required=True)

    backup = subparsers.add_parser("backup")
    backup.add_argument("--output-dir", type=Path, required=True)
    backup.add_argument("--keep", type=int, default=30)

    verify = subparsers.add_parser("verify")
    verify.add_argument("snapshot", type=Path)

    restore = subparsers.add_parser("restore")
    restore.add_argument("snapshot", type=Path)
    restore.add_argument("--confirm-database", required=True)
    restore.add_argument("--allow-different-database", action="store_true")

    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> None:
    args = parse_args(arguments)
    settings = get_settings()
    if args.command == "backup":
        if not settings.backup_database_url:
            raise RuntimeError(
                "BACKUP_DATABASE_URL is required and must use a dedicated read-only BYPASSRLS role"
            )
        snapshot_path = create_snapshot(
            settings.backup_database_url,
            args.output_dir,
            keep=args.keep,
        )
        print(snapshot_path)
    elif args.command == "verify":
        verify_snapshot(args.snapshot)
        print(f"Verified {args.snapshot}")
    else:
        restore_snapshot(
            settings.schema_database_url,
            args.snapshot,
            args.confirm_database,
            migrate_and_grant.main,
            allow_database_mismatch=args.allow_different_database,
        )
        print(f"Restored {args.snapshot}")


if __name__ == "__main__":
    main()
