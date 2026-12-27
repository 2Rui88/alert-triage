"""Lightweight versioned MongoDB migration runner.

Usage:
    python -m app.infra.migrate upgrade [--to VERSION]
    python -m app.infra.migrate downgrade [--to VERSION]
    python -m app.infra.migrate status

Migration modules live in ``backend/migrations/versions`` and expose async ``upgrade(db)`` and
``downgrade(db)`` functions plus ``VERSION`` and ``DESCRIPTION`` constants.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient

from app.settings import Settings, load_settings


@dataclass(frozen=True, slots=True)
class MigrationModule:
    version: str
    description: str
    upgrade: Any
    downgrade: Any
    path: Path


def _load_module(path: Path) -> ModuleType:
    module_name = f"alert_triage_migration_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load migration module {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def discover_migrations(versions_dir: Path) -> list[MigrationModule]:
    if not versions_dir.is_dir():
        raise FileNotFoundError(f"Migration directory not found: {versions_dir}")
    migrations: list[MigrationModule] = []
    for path in sorted(versions_dir.glob("*.py")):
        if path.name.startswith("_"):
            continue
        module = _load_module(path)
        for attribute in ("VERSION", "DESCRIPTION", "upgrade", "downgrade"):
            if not hasattr(module, attribute):
                raise RuntimeError(f"Migration {path} is missing {attribute}")
        migrations.append(
            MigrationModule(
                version=str(module.VERSION),
                description=str(module.DESCRIPTION),
                upgrade=module.upgrade,
                downgrade=module.downgrade,
                path=path,
            )
        )
    versions = [migration.version for migration in migrations]
    if len(versions) != len(set(versions)):
        raise RuntimeError("Duplicate migration versions detected")
    return sorted(migrations, key=lambda migration: migration.version)


def migrations_dir(settings: Settings) -> Path:
    return settings.project_root / "backend" / "migrations" / "versions"


async def applied_versions(db: Any) -> list[str]:
    documents = await db.schema_migrations.find({}).sort([("_id", 1)]).to_list(length=None)
    return [str(document["_id"]) for document in documents]


async def upgrade_database(
    db: Any,
    *,
    versions_dir: Path,
    target: str | None = None,
) -> list[str]:
    migrations = discover_migrations(versions_dir)
    if target is not None and target not in {migration.version for migration in migrations}:
        raise ValueError(f"Unknown target migration: {target}")
    applied = set(await applied_versions(db))
    performed: list[str] = []
    for migration in migrations:
        if target is not None and migration.version > target:
            break
        if migration.version in applied:
            continue
        await migration.upgrade(db)
        await db.schema_migrations.insert_one(
            {
                "_id": migration.version,
                "description": migration.description,
                "applied_at": datetime.now(UTC),
            }
        )
        performed.append(migration.version)
    return performed


async def downgrade_database(
    db: Any,
    *,
    versions_dir: Path,
    target: str | None = None,
) -> list[str]:
    migrations = discover_migrations(versions_dir)
    by_version = {migration.version: migration for migration in migrations}
    applied = await applied_versions(db)
    performed: list[str] = []
    for version in sorted(applied, reverse=True):
        if target is not None and version <= target:
            break
        migration = by_version.get(version)
        if migration is None:
            raise RuntimeError(f"Applied migration {version} is not present in source")
        await migration.downgrade(db)
        await db.schema_migrations.delete_one({"_id": version})
        performed.append(version)
    return performed


async def status_database(db: Any, *, versions_dir: Path) -> list[dict[str, Any]]:
    migrations = discover_migrations(versions_dir)
    applied = await applied_versions(db)
    return [
        {
            "version": migration.version,
            "description": migration.description,
            "applied": migration.version in applied,
        }
        for migration in migrations
    ]


async def _run_cli(settings: Settings, command: str, target: str | None, versions: Path) -> int:
    client = AsyncIOMotorClient(settings.mongo.uri, tz_aware=True)
    db = client[settings.mongo.database]
    try:
        if command == "upgrade":
            performed = await upgrade_database(db, versions_dir=versions, target=target)
            print("applied:", ", ".join(performed) if performed else "(none)")
        elif command == "downgrade":
            performed = await downgrade_database(db, versions_dir=versions, target=target)
            print("reverted:", ", ".join(performed) if performed else "(none)")
        else:
            for row in await status_database(db, versions_dir=versions):
                state = "applied" if row["applied"] else "pending"
                print(f"{row['version']}  {state}  {row['description']}")
        return 0
    finally:
        client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Alert Triage MongoDB migrations")
    parser.add_argument("command", choices=["upgrade", "downgrade", "status"])
    parser.add_argument("--to", dest="target", default=None)
    parser.add_argument("--migrations-dir", default=None)
    args = parser.parse_args(argv)
    settings = load_settings()
    versions = Path(args.migrations_dir).resolve() if args.migrations_dir else migrations_dir(settings)
    return asyncio.run(_run_cli(settings, args.command, args.target, versions))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
