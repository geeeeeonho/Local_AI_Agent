"""Startup orchestration without touching Windows registry, ACLs or processes."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from integrations.ollama import sharing
from services.system import ollama_startup as startup
from integrations.windows import acl, machine, program_security
from installer.steps import machine as machine_step, ollama
from core import runtime_root, ollama_paths
from launcher.services import ollama as broker
from services.network import ownership
import project_paths


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    root, target, home = (tmp_path / name for name in ("LocalAI", "LLM_Models", "home"))
    for folder in (root, target, home):
        folder.mkdir()
    monkeypatch.setattr(acl, "on_windows", lambda *a, **k: True)
    monkeypatch.setattr(runtime_root, "WINDOWS_ROOT", root)
    monkeypatch.setattr(runtime_root, "WINDOWS_MODELS_DIR", target)
    monkeypatch.setattr(project_paths, "RUNTIME_ROOT", root)
    monkeypatch.setattr(project_paths, "ENV_DIR", root / "environment")
    monkeypatch.setattr(project_paths, "RUNTIME_LOCK_PATH", root / "environment" / "desktop-runtime.lock")
    monkeypatch.setattr(ollama_paths, "home", lambda: home)
    monkeypatch.setattr(machine, "load_trusted_policy", lambda root: object())
    monkeypatch.setattr(program_security, "verify", lambda *a: [])
    state = SimpleNamespace(root=root, target=target, home=home, running=False,
                            role="admin", calls=[])
    monkeypatch.setattr(machine_step, "current_role", lambda root: state.role)
    monkeypatch.setattr(sharing, "_make_link",
                        lambda link, target, **kw: link.symlink_to(target, target_is_directory=True))
    monkeypatch.setattr(sharing, "connect_external_store",
                        lambda target: state.calls.append("publish") or
                        {"ok": True, "machine_ok": True, "message": ""})
    monkeypatch.setattr(startup, "_machine_configuration", lambda t, e, r: (r, True))
    monkeypatch.setattr(ollama, "disable_login_autostart_everywhere", lambda profiles: [])
    monkeypatch.setattr(ownership, "RuntimeOwner",
                        lambda path: SimpleNamespace(acquire=lambda: state.calls.append("lock"),
                                                     release=lambda: state.calls.append("release")))
    class Broker:
        READY, NOTHING_INSTALLED = "ready", "empty"
        last_error = ""
        def is_running(self): return state.running
        def _listener_pid(self): return 123 if state.running else None
        def is_installed(self): return True
        def ensure_running(self, *, allow_restart):
            assert not allow_restart
            state.calls.append("ensure")
            state.running = True
            return True
        def inspect_store(self): return self.NOTHING_INSTALLED, {}
    monkeypatch.setattr(broker, "OllamaService", lambda *a, **k: Broker())
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    return state


def test_missing_old_alias_is_safe_even_with_running_server(desktop):
    desktop.running = True
    assert startup.reconcile(desktop.target) == ""
    assert (desktop.root / "models").resolve() == desktop.target
    assert (desktop.home / ".ollama" / "models").resolve() == desktop.target
    assert desktop.calls.count("ensure") == 1
    assert "publish" in desktop.calls


def test_existing_legacy_store_does_not_block_configuration_or_import(desktop, monkeypatch):
    legacy = desktop.root / "models"
    legacy.mkdir()
    (legacy / "original").write_text("original")
    desktop.running = True
    from integrations.ollama import migration
    monkeypatch.setattr(migration, "import_store",
                        lambda *a, **k: pytest.fail("startup must not import models"))
    message = startup.reconcile(desktop.target, strict=True)
    assert "--migrate-models" in message
    assert "publish" in desktop.calls and "ensure" in desktop.calls
    assert not legacy.is_symlink()
    assert (legacy / "original").read_text() == "original"
    assert not (desktop.target / "original").exists()


def test_admin_private_models_stay_in_place(desktop, monkeypatch):
    private = desktop.home / ".ollama" / "models"
    private.mkdir(parents=True)
    (private / "original").write_text("personal")
    from integrations.ollama import migration
    monkeypatch.setattr(migration, "import_store",
                        lambda *a, **k: pytest.fail("startup must not import models"))
    assert "--migrate-models" in startup.reconcile(desktop.target)
    assert (private / "original").read_text() == "personal"
    assert not private.is_symlink()
    assert "publish" in desktop.calls


def test_second_launch_does_not_repeat_migration(desktop):
    assert startup.reconcile(desktop.target) == ""
    desktop.calls.clear()
    assert startup.reconcile(desktop.target) == ""
    assert desktop.calls == ["publish", "ensure"]


def test_standard_account_personal_models_are_not_copied(desktop):
    desktop.role = "user"
    private = desktop.home / ".ollama" / "models"
    private.mkdir(parents=True)
    (private / "original").write_text("personal")
    message = startup.reconcile(desktop.target)
    assert "개인 모델" in message
    assert (private / "original").read_text() == "personal"
    assert "publish" in desktop.calls and "ensure" in desktop.calls



def test_existing_profile_junction_is_not_a_second_source(desktop, monkeypatch):
    legacy = desktop.root / "models"
    legacy.mkdir()
    (legacy / "original").write_text("original")
    profile = desktop.home / ".ollama" / "models"
    profile.parent.mkdir()
    sharing._make_link(profile, legacy)
    from integrations.ollama import migration
    monkeypatch.setattr(migration, "import_store",
                        lambda *a, **k: pytest.fail("startup must not import models"))
    message = startup.reconcile(desktop.target, strict=True)
    assert "기존 공용 모델" in message
    assert "개인 모델 원본" not in message
    assert profile.resolve() == legacy
    assert "publish" in desktop.calls
