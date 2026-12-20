"""Read-only plan and explicit offline migration with real temporary files."""
import hashlib
import json

import pytest

from integrations.ollama import migration, sharing
from tools import migrate_models


def _model(root, content=b"weights", tag="latest"):
    digest = hashlib.sha256(content).hexdigest()
    blob = root / "blobs" / ("sha256-" + digest)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(content)
    manifest = root / "manifests" / "registry.ollama.ai" / "library" / "model" / tag
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"layers": [{"digest": "sha256:" + digest,
                                               "size": len(content)}]}))
    return blob, manifest


@pytest.fixture
def stores(tmp_path, monkeypatch):
    legacy, home, target = (tmp_path / name for name in ("legacy", "home", "target"))
    for root in (legacy, home, target):
        root.mkdir()
    monkeypatch.setattr(sharing, "_make_link",
                        lambda link, target, **kw: link.symlink_to(target, target_is_directory=True))
    profile = home / ".ollama" / "models"
    profile.parent.mkdir()
    sharing._make_link(profile, legacy)
    return legacy, home, target


def test_check_counts_linked_source_once_without_writes(stores):
    legacy, home, target = stores
    _model(legacy, b"same")
    _model(target, b"same")
    _model(legacy, b"new", "new")
    before = set(target.rglob("*"))
    report = migrate_models.plan(*stores)
    assert report["target_models"] == 1
    assert len(report["stores"]) == 1
    assert report["new_models"] == 1
    assert report["duplicate_tags"] == ["model:latest"]
    assert report["missing_bytes"] == 3
    assert report["reused_bytes"] == 4
    assert set(target.rglob("*")) == before
    assert not legacy.is_symlink()


def test_apply_preserves_one_backup_and_reuses_identical_blob(stores, monkeypatch):
    legacy, home, target = stores
    _model(legacy, b"same")
    _model(target, b"same")
    _model(legacy, b"new", "new")
    monkeypatch.setattr(migrate_models, "_require_offline", lambda: None)
    migrate_models._apply(*stores)
    assert legacy.resolve() == target
    assert (home / ".ollama" / "models").resolve() == target
    assert len(list((target / "blobs").iterdir())) == 2
    backups = list(legacy.parent.glob("models.localai-backup-*"))
    assert len(backups) == 1
    assert len(list((backups[0] / "blobs").iterdir())) == 2
    migrate_models._apply(*stores)
    assert list(legacy.parent.glob("models.localai-backup-*")) == backups


def test_conflicting_tag_prevents_all_retirement(stores, monkeypatch):
    legacy, home, target = stores
    _model(legacy, b"old")
    _, current = _model(target, b"new")
    before = current.read_bytes()
    monkeypatch.setattr(migrate_models, "_require_offline", lambda: None)
    with pytest.raises(RuntimeError, match="Conflicting model tags"):
        migrate_models._apply(*stores)
    assert current.read_bytes() == before
    assert not legacy.is_symlink()
    assert not list(legacy.parent.glob("models.localai-backup-*"))


def test_daemon_reappearing_after_copy_preserves_source(stores, monkeypatch):
    legacy, home, target = stores
    _, manifest = _model(legacy)
    calls = []
    def offline():
        calls.append(True)
        if len(calls) == 2:
            raise RuntimeError("server restarted")
    monkeypatch.setattr(migrate_models, "_require_offline", offline)
    with pytest.raises(RuntimeError, match="server restarted"):
        migrate_models._apply(*stores)
    assert manifest.is_file()
    assert not legacy.is_symlink()
    assert not list(legacy.parent.glob("models.localai-backup-*"))


def test_real_private_source_is_imported_only_on_apply(stores, monkeypatch):
    legacy, home, target = stores
    profile = home / ".ollama" / "models"
    profile.unlink()
    _model(legacy, b"legacy")
    _model(profile, b"private", "private")
    assert len(migrate_models.plan(*stores)["stores"]) == 2
    assert not profile.is_symlink()
    monkeypatch.setattr(migrate_models, "_require_offline", lambda: None)
    migrate_models._apply(*stores)
    assert profile.resolve() == target
    assert len(list((target / "blobs").iterdir())) == 2
    assert len(list(profile.parent.glob("models.localai-backup-*"))) == 1
