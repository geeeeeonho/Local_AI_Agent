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


# ── an account's default store (~/.ollama/models) points at the shared one ──

def _store(tmp_path):
    store = tmp_path / 'LocalAI' / 'models'
    (store / 'manifests').mkdir(parents=True)
    return store


def test_an_account_with_no_store_of_its_own_is_linked(tmp_path):
    store, home = _store(tmp_path), tmp_path / 'alice'
    home.mkdir()

    assert sharing.link_profile_store(home, store, windows=False) == sharing.LINKED
    assert (home / '.ollama' / 'models' / 'manifests').is_dir()


def test_the_empty_folders_ollama_makes_on_first_start_are_replaced(tmp_path):
    store, home = _store(tmp_path), tmp_path / 'alice'
    (home / '.ollama' / 'models' / 'blobs').mkdir(parents=True)
    (home / '.ollama' / 'models' / 'manifests').mkdir()
    key = home / '.ollama' / 'id_ed25519'
    key.write_text('private')

    assert sharing.link_profile_store(home, store, windows=False) == sharing.LINKED
    assert key.read_text() == 'private', ".ollama itself is the account's"


def test_models_an_account_pulled_for_itself_are_left_alone(tmp_path):
    store, home = _store(tmp_path), tmp_path / 'bob'
    blob = home / '.ollama' / 'models' / 'blobs' / 'sha256-1'
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b'GGUF')

    assert sharing.link_profile_store(home, store, windows=False) == sharing.HOLDS_MODELS
    assert blob.read_bytes() == b'GGUF'
    assert not sharing._is_link(home / '.ollama' / 'models')


def test_linking_again_changes_nothing(tmp_path):
    store, home = _store(tmp_path), tmp_path / 'alice'
    home.mkdir()
    sharing.link_profile_store(home, store, windows=False)

    assert sharing.link_profile_store(home, store, windows=False) == sharing.ALREADY_LINKED


def test_a_link_the_account_made_elsewhere_is_kept(tmp_path):
    store, home = _store(tmp_path), tmp_path / 'carol'
    elsewhere = tmp_path / 'D' / 'models'
    elsewhere.mkdir(parents=True)
    (home / '.ollama').mkdir(parents=True)
    (home / '.ollama' / 'models').symlink_to(elsewhere, target_is_directory=True)

    assert sharing.link_profile_store(home, store, windows=False) == sharing.OTHER_LINK
    assert Path(sharing._link_target(home / '.ollama' / 'models')) == elsewhere


def test_nothing_is_linked_to_a_store_that_is_not_there(tmp_path):
    home = tmp_path / 'alice'
    home.mkdir()

    assert sharing.link_profile_store(home, tmp_path / 'missing', windows=False) == sharing.NO_STORE
    assert not (home / '.ollama').exists()


def test_launching_connects_this_account_only(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama_step, '_is_windows', lambda: True)
    monkeypatch.setattr(sharing, '_make_link', lambda link, target, windows=None:
                        link.symlink_to(target, target_is_directory=True))
    store, home = _store(tmp_path), tmp_path / 'alice'
    entry = _startup_entry(home)
    other = _startup_entry(tmp_path / 'bob')

    assert ollama_step.connect_account(store, home=home) == sharing.LINKED
    assert not entry.exists()
    assert other.exists(), 'another account is setup\'s to change'


def test_launching_off_windows_touches_no_home(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama_step, '_is_windows', lambda: False)
    home = tmp_path / 'dev'
    home.mkdir()

    assert ollama_step.connect_account(_store(tmp_path), home=home) == ''
    assert not (home / '.ollama').exists()


def test_a_launch_that_cannot_connect_still_starts(monkeypatch):
    from services.system import bootstrap

    def broken(model_dir, home=None):
        raise RuntimeError('anything')
    monkeypatch.setattr(ollama_step, 'connect_account', broken)

    assert bootstrap.connect_account_to_shared_ollama('C:/LocalAI/models') == ''
