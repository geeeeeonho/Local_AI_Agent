"""The shared broker is the Ollama every account finds and starts.

OllamaSetup is per user: only the installing account had the broker's folder
on its PATH, and an account with an Ollama of its own started it at sign-in
on 11434 with that account's private store.
"""
from pathlib import Path

from installer.steps import ollama as ollama_step
from integrations.ollama import sharing


def test_the_broker_goes_first_and_nothing_else_moves():
    value = r'C:\Windows\system32;C:\LocalAI\ollama\;C:\Tools'
    assert sharing._path_with_first(value, Path(r'C:\LocalAI\ollama')) == \
        r'C:\LocalAI\ollama;C:\Windows\system32;C:\Tools'


def test_a_path_with_the_broker_first_is_not_written_again(monkeypatch):
    writes = []
    monkeypatch.setattr(sharing, '_read_machine_path',
                        lambda: (r'C:\LocalAI\ollama;C:\Windows', 2))
    monkeypatch.setattr(sharing, '_write_machine_path',
                        lambda value, kind: writes.append(value) or True)

    assert sharing.publish_machine_path(Path(r'C:\LocalAI\ollama'), windows=True)
    assert writes == []


def test_the_machine_path_keeps_its_registry_type(monkeypatch):
    writes = []
    monkeypatch.setattr(sharing, '_read_machine_path', lambda: (r'%SystemRoot%;C:\Tools', 2))
    monkeypatch.setattr(sharing, '_write_machine_path',
                        lambda value, kind: writes.append((value, kind)) or True)
    monkeypatch.setattr(sharing, '_announce_environment_change', lambda: None)

    assert sharing.publish_machine_path(Path(r'C:\LocalAI\ollama'), windows=True)
    assert writes == [(r'C:\LocalAI\ollama;%SystemRoot%;C:\Tools', 2)]


def test_an_unreadable_machine_path_is_reported(monkeypatch):
    monkeypatch.setattr(sharing, '_read_machine_path', lambda: None)
    assert not sharing.publish_machine_path(Path(r'C:\LocalAI\ollama'), windows=True)


def _startup_entry(profile):
    entry = profile / ollama_step.STARTUP_ENTRY
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b'lnk')
    return entry


def test_every_accounts_ollama_login_entry_goes(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama_step, '_is_windows', lambda: True)
    first, second = _startup_entry(tmp_path / 'alice'), _startup_entry(tmp_path / 'bob')
    without = tmp_path / 'carol'
    without.mkdir()

    left = ollama_step.disable_login_autostart_everywhere(
        [tmp_path / 'alice', tmp_path / 'bob', without])

    assert left == []
    assert not first.exists() and not second.exists()


def test_an_entry_that_could_not_go_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama_step, '_is_windows', lambda: True)
    entry = _startup_entry(tmp_path / 'alice')
    original = Path.unlink

    def refuse(self, *args, **kwargs):
        if self == entry:
            raise PermissionError('another account')
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', refuse)

    assert ollama_step.disable_login_autostart_everywhere([tmp_path / 'alice']) == [entry]


def test_nothing_is_touched_off_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama_step, '_is_windows', lambda: False)
    entry = _startup_entry(tmp_path / 'alice')

    assert ollama_step.disable_login_autostart_everywhere([tmp_path / 'alice']) == []
    assert entry.exists()
