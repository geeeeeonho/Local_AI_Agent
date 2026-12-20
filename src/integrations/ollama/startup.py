"""Repair the fixed machine model store before ordinary application use."""
from __future__ import annotations

import os
from pathlib import Path

from . import migration, sharing


def reconcile(model_dir, *, lock_held=False, start=True):
    """Return a diagnostic on partial repair; never terminate external servers."""
    if os.name != "nt":
        return ""
    from core import runtime_root, ollama_paths
    from project_paths import RUNTIME_ROOT, ENV_DIR, RUNTIME_LOCK_PATH
    from integrations.windows import machine, program_security
    from installer.steps import machine as machine_step, ollama
    from launcher.services.ollama import OllamaService
    from services.network.ownership import RuntimeOwner

    target = Path(model_dir)
    if (RUNTIME_ROOT != runtime_root.WINDOWS_ROOT or
            target != runtime_root.WINDOWS_MODELS_DIR):
        return ""
    legacy = RUNTIME_ROOT / runtime_root.MODELS
    home = ollama_paths.home()
    private = home / ".ollama" / "models"
    role = machine_step.current_role(RUNTIME_ROOT)
    policy = machine.load_trusted_policy(RUNTIME_ROOT)
    if policy is None:
        return "LocalAI administrator setup is required before model repair."
    svc = OllamaService(ENV_DIR, model_dir=target)
    owner = None
    try:
        # No privileged ACL repair against arbitrary paths.
        if program_security.verify(RUNTIME_ROOT, policy):
            if role != "admin":
                return "Run LocalAI once from the LocalAI administrator account to repair the shared store."
            program_security.ensure(RUNTIME_ROOT, policy)

        # A previous personal override must not win over the machine setting.
        result = sharing.connect_external_store(target)
        os.environ["OLLAMA_MODELS"] = str(target)
        if not result["ok"]:
            return result["message"]
        if role == "admin":
            # Best effort; the explicit child environment is still canonical.
            sharing.publish_machine_path(svc.exe.parent)
        ollama.disable_login_autostart_everywhere([home])

        legacy_pending = legacy.is_dir() and any(
            (legacy / name).exists() for name in ("manifests", "blobs", "speech", ".localai"))
        private_pending = (private.is_dir() and not sharing._is_link(private)
                           and sharing._holds_files(private))
        if legacy_pending or private_pending:
            if role != "admin":
                return "Existing models need migration by a LocalAI administrator; originals are preserved."
            if not lock_held:
                owner = RuntimeOwner(RUNTIME_LOCK_PATH)
                owner.acquire()
            # An external process can still be pulling even if /api/ps is empty.
            # Refuse all listeners for offline migration; do not kill one.
            if svc.is_running() or svc._listener_pid() is not None:
                return "Close the running Ollama once, then reopen LocalAI to import existing models."
            if legacy_pending:
                migration.import_store(legacy, target, legacy=True)
                # Keep old managed files as an inactive rollback backup.
                from uuid import uuid4
                legacy.rename(legacy.with_name("models.localai-backup-" + uuid4().hex[:12]))
            status = migration.migrate_profile(home, target, legacy_store=legacy)
        else:
            status = migration.migrate_profile(home, target, legacy_store=legacy)
        if status not in (sharing.LINKED, sharing.ALREADY_LINKED):
            return "Default Ollama model folder could not be linked: " + status
        if start and svc.is_installed() and not svc.ensure_running():
            return svc.last_error or "Ollama is not using the shared model store; restart the external Ollama."
        return ""
    except (OSError, RuntimeError, ValueError) as exc:
        return "Shared model repair incomplete (originals retained): " + str(exc)
    finally:
        if owner is not None:
            owner.release()
