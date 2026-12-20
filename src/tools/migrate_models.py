"""Explicit offline maintenance of the default Windows Ollama model store.

Check is read-only; apply requires the LocalAI administrator and stopped Ollama.
No other account's real private store or arbitrary path is traversed.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys

from integrations.ollama import migration, sharing
from launcher.models import model_index


def _records(root):
    root = Path(root)
    if not os.path.lexists(root):
        return []
    migration._regular(root, directory=True)
    v2 = root / "manifests-v2"
    if os.path.lexists(v2) and next(iter(migration._tree_files(v2)), None) is not None:
        raise RuntimeError("Unsupported manifests-v2: " + str(root))
    folder = root / "manifests"
    if not os.path.lexists(folder):
        return []
    errors = []
    records = model_index._manifest_records(root, errors)
    if errors:
        raise RuntimeError("Unreadable manifests: " + str(errors[0]))
    return records


def _sources(legacy, home, target):
    """One entry per real source; old-path aliases must not count twice."""
    legacy, home, target = map(Path, (legacy, home, target))
    private = home / ".ollama" / "models"
    if os.path.lexists(private.parent):
        migration._regular(private.parent, directory=True)
    sources = []
    for path, managed in ((legacy, True), (private, False)):
        if sharing._is_link(path):
            if migration.points_to(path, target):
                continue
            if not managed and migration.points_to(path, legacy):
                continue
            raise RuntimeError("Unexpected model folder link: " + str(path))
        if os.path.lexists(path):
            migration._regular(path, directory=True)
            sources.append((path, managed))
    return sources


def _blob_info(root, layer):
    blob = Path(root) / "blobs" / layer["file_name"]
    migration._regular(blob.parent, directory=True)
    info = migration._regular(blob)
    if info.st_size != layer["size_bytes"]:
        raise RuntimeError("Incomplete blob: " + str(blob))
    return info.st_size


def plan(legacy, home, target):
    """Read metadata only. Blob content is hashed by import_store at apply."""
    target = Path(target)
    sources = _sources(legacy, home, target)
    existing = _records(target)
    tags, known_blobs, missing_blobs = {}, {}, {}
    conflicts = []
    duplicate_tags = set()
    new_tags = set()
    for record in existing:
        rel = record["manifest"]
        tags[rel.casefold()] = migration._hash(target / rel)
    stores = []
    for path, managed in sources:
        records = _records(path)
        stores.append((path, [record['name'] for record in records]))
        for record in records:
            rel = record["manifest"]
            key = rel.casefold()
            digest = migration._hash(path / rel)
            if key in tags:
                if tags[key] != digest:
                    conflicts.append(rel)
                else:
                    duplicate_tags.add(record["name"])
            else:
                new_tags.add(key)
            tags.setdefault(key, digest)
            for layer in record["layers"]:
                name = layer["file_name"]
                size = _blob_info(path, layer)
                if name in known_blobs and known_blobs[name] != size:
                    raise RuntimeError("Conflicting blob size: " + name)
                known_blobs[name] = size
                dest = target / "blobs" / name
                if os.path.lexists(dest):
                    _blob_info(target, layer)
                else:
                    missing_blobs[name] = size
    return {"target_models": len(existing), "target_tags": [r["name"] for r in existing],
            "stores": stores, "sources": sources,
            "new_models": len(new_tags), "conflicts": sorted(set(conflicts)),
            "duplicate_tags": sorted(duplicate_tags),
            "missing_bytes": sum(missing_blobs.values()),
            "reused_bytes": sum(size for name, size in known_blobs.items()
                                if name not in missing_blobs)}


def _show(report, legacy, home, target):
    print("Target:", target, "| manifests:", report["target_models"])
    for tag in report["target_tags"]:
        print("  ", tag)
    for path, tags in report["stores"]:
        print("Source:", path, "| manifests:", len(tags))
        for tag in tags:
            print("  ", tag)
    for path in (Path(legacy), Path(home) / ".ollama" / "models"):
        if sharing._is_link(path):
            print("Link (not a second physical store):", path, "->", sharing._link_target(path))
        if path.parent.is_dir():
            for backup in sorted(path.parent.glob("models.localai-backup-*")):
                if not sharing._is_link(backup):
                    print("Retained backup:", backup)
    print("New model tags:", report["new_models"])
    for tag in report["duplicate_tags"]:
        print("Identical model manifest (duplicate tag):", tag)
    print("Existing blob bytes reusable (hash verified on apply):",
          report["reused_bytes"], "(%.2f GiB)" % (report["reused_bytes"] / 1024**3))
    print("Additional blob bytes needed (estimate):",
          report["missing_bytes"], "(%.2f GiB)" % (report["missing_bytes"] / 1024**3))
    for conflict in report["conflicts"]:
        print("Conflicting model tag:", conflict)


def _require_offline():
    # Do not rely on /api/ps: an idle daemon may be pulling on another port.
    # Query every local Ollama process without terminating anything.
    from integrations.windows import acl
    from launcher.services.ollama import OllamaService
    from project_paths import ENV_DIR
    result = acl.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                      "$ErrorActionPreference='Stop'; "
                      "Get-CimInstance Win32_Process | Where-Object "
                      "{$_.Name -match '^ollama.*\\.exe$'} | "
                      "ForEach-Object { $_.ProcessId }"], timeout=30)
    if result is None or result.returncode != 0:
        raise RuntimeError("Could not verify Ollama is stopped.")
    if (result.stdout or "").strip():
        raise RuntimeError("Exit all Ollama servers/tray processes, then retry.")
    svc = OllamaService(ENV_DIR)
    if svc.is_running() or svc._listener_pid() is not None:
        raise RuntimeError("Ollama port is still active; close the server and retry.")


def _apply(legacy, home, target):
    report = plan(legacy, home, target)
    _show(report, legacy, home, target)
    if report["conflicts"]:
        raise RuntimeError("Conflicting model tags; originals retained.")
    # Blob bytes only: speech, metadata and filesystem overhead need space too.
    if shutil.disk_usage(target).free < report["missing_bytes"]:
        raise RuntimeError("Insufficient free space for verified import.")
    _require_offline()
    migration.migrate_legacy(legacy, target, before_retire=_require_offline)
    _require_offline()
    status = migration.migrate_profile(home, target, legacy_store=legacy,
                                       before_retire=_require_offline)
    if status not in (sharing.LINKED, sharing.ALREADY_LINKED):
        raise RuntimeError("Current account folder not linked: " + status)
    _show(plan(legacy, home, target), legacy, home, target)
    print("Import complete. Originals retained as backups. Restart Ollama and check ollama list.")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--migrate-models"]:
        argv.pop(0)
    parser = argparse.ArgumentParser(prog="RUN.bat --migrate-models",
                                     description="Check or explicitly import existing Ollama models")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Read-only plan (default)")
    mode.add_argument("--apply", action="store_true", help="Verify and import; preserve originals")
    args = parser.parse_args(argv)
    from integrations.windows import acl, machine, program_security
    from core import runtime_root, ollama_paths
    from project_paths import RUNTIME_ROOT, MODEL_STORAGE_DIR, RUNTIME_LOCK_PATH
    from installer.steps import machine as machine_step
    from services.network.ownership import RuntimeOwner
    target = Path(MODEL_STORAGE_DIR)
    legacy = Path(RUNTIME_ROOT) / runtime_root.MODELS
    home = ollama_paths.home()
    owner = None
    try:
        if (not acl.on_windows() or RUNTIME_ROOT != runtime_root.WINDOWS_ROOT
                or target != runtime_root.WINDOWS_MODELS_DIR):
            raise RuntimeError("This command is for the default Windows LocalAI installation.")
        if not args.apply:
            report = plan(legacy, home, target)
            _show(report, legacy, home, target)
            print("Read-only check; no files changed.")
            return 1 if report["conflicts"] else 0
        from core.program_integrity import check_running_copy
        check_running_copy()
        if machine_step.current_role(RUNTIME_ROOT) != "admin":
            raise RuntimeError("Run as a LocalAI administrator.")
        policy = machine.load_trusted_policy(RUNTIME_ROOT)
        if policy is None:
            raise RuntimeError("Run current LocalAI setup first.")
        if program_security.verify(RUNTIME_ROOT, policy):
            raise RuntimeError("Shared store permissions need repair; run current LocalAI setup first.")
        migration._regular(target, directory=True)
        owner = RuntimeOwner(RUNTIME_LOCK_PATH)
        owner.acquire()
        _require_offline()
        _apply(legacy, home, target)
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print("Migration not completed:", exc, file=sys.stderr)
        return 1
    finally:
        if owner is not None:
            owner.release()


if __name__ == "__main__":
    sys.exit(main())
