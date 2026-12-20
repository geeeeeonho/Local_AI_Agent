"""Startup orchestration without touching Windows registry, ACLs or processes."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from integrations.ollama import sharing, startup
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


def test_running_server_blocks_real_legacy_import_before_publication(desktop):
    (desktop.root / "models").mkdir()
    desktop.running = True
    assert "Ollama" in startup.reconcile(desktop.target)
    assert "publish" not in desktop.calls
    assert not (desktop.root / "models").is_symlink()
    assert desktop.calls == ["lock", "release"]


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
