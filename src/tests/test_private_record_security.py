"""기록 저장 실패-차단 및 공용 서버 로그 미기록의 계약 검사."""
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_windows_private_record_requires_dpapi(monkeypatch, tmp_path):
    from core import vault
    monkeypatch.setattr(vault, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(vault, 'is_private_path', lambda _path: True)
    monkeypatch.setattr(vault, 'protector', lambda: None)
    with pytest.raises(vault.VaultError, match='DPAPI'):
        vault.require_private_record_encryption(tmp_path / 'personal.json')
    with pytest.raises(vault.VaultError, match='DPAPI'):
        vault.should_protect(tmp_path / 'personal.json')


def test_non_windows_dev_mode_keeps_existing_plaintext_behavior(monkeypatch, tmp_path):
    from core import vault
    monkeypatch.setattr(vault, 'os', SimpleNamespace(name='posix'))
    monkeypatch.setattr(vault, 'is_private_path', lambda _path: True)
    monkeypatch.setattr(vault, 'protector', lambda: None)
    vault.require_private_record_encryption(tmp_path / 'dev.json')
    assert not vault.should_protect(tmp_path / 'dev.json')


def test_shared_ollama_output_is_not_persisted(tmp_path, monkeypatch):
    from launcher.services import ollama as module
    launched = {}

    class Process:
        pid = 1

    monkeypatch.setattr(module.subprocess, 'Popen',
                        lambda command, **kw: launched.update(kw) or Process())
    svc = module.OllamaService(tmp_path / 'environment', model_dir=tmp_path / 'models')
    svc._launch()
    assert launched['stdout'] is module.subprocess.DEVNULL
    assert launched['stderr'] is module.subprocess.DEVNULL


def test_private_calendar_path_composition(tmp_path):
    from services.tools.calendar import CalendarService
    data = tmp_path / 'users' / 'Alice' / 'user_data'
    service = CalendarService(data / 'tools' / 'calendar' / 'items.json')
    assert service.path == data / 'tools' / 'calendar' / 'items.json'
    assert service.list_items() == []
