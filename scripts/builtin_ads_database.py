"""Select an explicitly supplied, untracked connection resource for a private build."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ads_database import builtin_connection_settings

_RESOURCE_ENV_VARS = {
    "ads_database.json": "HQYL_ADS_DATABASE_RESOURCE",
    "erp_sku_database.json": "HQYL_ERP_SKU_DATABASE_RESOURCE",
}


def _external_resource(source_path: str, project_root: Path, resource_name: str) -> Path | None:
    if not source_path:
        return None
    source = Path(source_path)
    if not source.is_absolute() or source.is_symlink() or not source.is_file():
        raise ValueError("The authorized database resource must be an existing absolute file path")
    source = source.resolve()
    if source.name != resource_name or source.is_relative_to(project_root.resolve()):
        raise ValueError("The private database resource must be outside the exported source directory")
    repository = subprocess.run(
        ["git", "-C", str(source.parent), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    if repository.returncode and any((parent / ".git").exists() for parent in source.parents):
        raise ValueError("Unable to verify the private database resource's Git status")
    if repository.returncode == 0:
        root = Path(repository.stdout.strip()).resolve()
        tracked = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--error-unmatch", "--", source.relative_to(root).as_posix()],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if tracked.returncode == 0:
            raise ValueError("A database connection resource must not be tracked in Git")
        if tracked.returncode != 1:
            raise ValueError("Unable to verify the private database resource's Git status")
    return source


def release_connection_data(source_path: str, project_root: Path) -> list[tuple[str, str]]:
    source = _external_resource(source_path, project_root, "ads_database.json")
    if source is None:
        return []
    if not builtin_connection_settings(source):
        raise ValueError("The authorized database resource is missing")
    return [(str(source), "backend/resources")]


def release_erp_sku_connection_data(source_path: str, project_root: Path) -> list[tuple[str, str]]:
    from backend.services.erp_sku_earliest_store_repository import builtin_database_settings

    source = _external_resource(source_path, project_root, "erp_sku_database.json")
    if source is None:
        return []
    if builtin_database_settings(source) is None:
        raise ValueError("The authorized ERP database resource is missing")
    return [(str(source), "backend/resources")]


def _resource_validator(resource_name: str):
    if resource_name == "ads_database.json":
        return release_connection_data
    if resource_name == "erp_sku_database.json":
        return release_erp_sku_connection_data
    raise ValueError(f"Unknown private database resource: {resource_name}")


def default_private_resource_candidates(resource_name: str, local_app_data: str | None = None) -> list[Path]:
    base_text = os.environ.get("LOCALAPPDATA", "") if local_app_data is None else local_app_data
    if not str(base_text).strip():
        if resource_name not in _RESOURCE_ENV_VARS:
            raise ValueError(f"Unknown private database resource: {resource_name}")
        return []
    base = Path(base_text) / "HQYL" / "private-releases"
    if resource_name == "ads_database.json":
        return [base / "current" / "ads_database.json", base / "1.0.6" / "ads_database.json"]
    if resource_name == "erp_sku_database.json":
        return [base / "current" / "erp_sku_database.json"]
    raise ValueError(f"Unknown private database resource: {resource_name}")


def resolve_private_resource(
    env_value: str,
    resource_name: str,
    project_root: Path,
    *,
    local_app_data: str | None = None,
) -> Path | None:
    validator = _resource_validator(resource_name)
    explicit = str(env_value or "").strip()
    if explicit:
        result = validator(explicit, project_root)
        return Path(result[0][0]) if result else None
    for candidate in default_private_resource_candidates(resource_name, local_app_data):
        if candidate.exists() or candidate.is_symlink():
            result = validator(str(candidate), project_root)
            return Path(result[0][0]) if result else None
    return None


def verify_bundled_resources(resources_dir: Path) -> dict[str, bool]:
    from backend.services.erp_sku_earliest_store_repository import SkuQueryError, builtin_database_settings

    ads_path = resources_dir / "ads_database.json"
    if not ads_path.is_file():
        raise ValueError("Bundled ads_database.json is missing")
    try:
        if not builtin_connection_settings(ads_path):
            raise ValueError("Bundled ads_database.json is invalid")
    except ValueError:
        raise ValueError("Bundled ads_database.json is invalid") from None

    erp_path = resources_dir / "erp_sku_database.json"
    if not erp_path.is_file():
        raise ValueError("Bundled erp_sku_database.json is missing")
    try:
        if builtin_database_settings(erp_path) is None:
            raise ValueError("Bundled erp_sku_database.json is invalid")
    except (ValueError, SkuQueryError):
        raise ValueError("Bundled erp_sku_database.json is invalid") from None

    return {"ads_database": True, "erp_sku_database": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve and verify private build-time database resources.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--resolve", metavar="RESOURCE_NAME", help="Resolve private resource file path")
    group.add_argument("--verify-bundled", metavar="RESOURCES_DIR", help="Verify bundled resources directory")
    parser.add_argument("--project-root", default=str(Path(__file__).resolve().parents[1]), help="Project root path")
    args = parser.parse_args(argv)

    try:
        if args.resolve:
            env_name = _RESOURCE_ENV_VARS.get(args.resolve)
            if env_name is None:
                raise ValueError(f"Unknown private database resource: {args.resolve}")
            resolved = resolve_private_resource(
                os.environ.get(env_name, ""),
                args.resolve,
                Path(args.project_root),
            )
            if resolved is None:
                print(f"Missing private database resource: {args.resolve}", file=sys.stderr)
                return 1
            print(str(resolved))
            return 0

        report = verify_bundled_resources(Path(args.verify_bundled))
        print(json.dumps(report, ensure_ascii=True))
        return 0
    except Exception as exc:  # noqa: BLE001 - emit concise non-secret error only
        print(f"Private database resource check failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
