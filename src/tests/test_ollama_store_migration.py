import hashlib
import json
from pathlib import Path

import pytest

from integrations.ollama import migration, sharing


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


def test_verified_import_and_deduplication(tmp_path):
    source, target = tmp_path / "old", tmp_path / "shared"
    target.mkdir()
    blob, manifest = _model(source)
    migration.import_store(source, target)
    migration.import_store(source, target)
    assert (target / blob.relative_to(source)).read_bytes() == blob.read_bytes()
    assert (target / manifest.relative_to(source)).read_bytes() == manifest.read_bytes()
    assert len(list((target / "blobs").iterdir())) == 1
    assert source.exists()


def test_tag_conflict_preserves_both_stores(tmp_path):
    source, target = tmp_path / "old", tmp_path / "shared"
    _, old = _model(source, b"one")
    _, new = _model(target, b"two")
    before = new.read_bytes()
    with pytest.raises(RuntimeError, match="Conflicting model tag"):
        migration.import_store(source, target)
    assert old.exists() and new.read_bytes() == before


def test_corrupt_blob_never_publishes_manifest(tmp_path):
    source, target = tmp_path / "old", tmp_path / "shared"
    target.mkdir()
    blob, manifest = _model(source)
    blob.write_bytes(b"changed")
    with pytest.raises(RuntimeError):
        migration.import_store(source, target)
    assert not (target / manifest.relative_to(source)).exists()
    assert blob.exists()


def test_private_store_becomes_link_and_backup(tmp_path, monkeypatch):
    home, target = tmp_path / "home", tmp_path / "shared"
    source = home / ".ollama" / "models"
    target.mkdir()
    _model(source)
    monkeypatch.setattr(sharing, "_make_link",
                        lambda link, target, **kw: link.symlink_to(target, target_is_directory=True))
    assert migration.migrate_profile(home, target) == sharing.LINKED
    assert source.resolve() == target.resolve()
    assert len(list(source.parent.glob("models.localai-backup-*"))) == 1
    assert migration.migrate_profile(home, target) == sharing.ALREADY_LINKED



def test_legacy_alias_keeps_other_account_links_working(tmp_path, monkeypatch):
    legacy, target = tmp_path / "LocalAI" / "models", tmp_path / "LLM_Models"
    target.mkdir()
    _, manifest = _model(legacy)
    rel = manifest.relative_to(legacy)
    homes = [tmp_path / "alice", tmp_path / "bob"]
    for home in homes:
        (home / ".ollama").mkdir(parents=True)
        (home / ".ollama" / "models").symlink_to(legacy, target_is_directory=True)
    monkeypatch.setattr(sharing, "_make_link",
                        lambda link, target, **kw: link.symlink_to(target, target_is_directory=True))
    assert migration.migrate_legacy(legacy, target) == sharing.LINKED
    for home in homes:
        assert (home / ".ollama" / "models" / rel).is_file()
        assert migration.migrate_profile(home, target, legacy_store=legacy) == sharing.ALREADY_LINKED
    assert migration.migrate_legacy(legacy, target) == sharing.ALREADY_LINKED


def test_legacy_link_failure_restores_original_directory(tmp_path, monkeypatch):
    source, target = tmp_path / "old", tmp_path / "shared"
    target.mkdir()
    _, manifest = _model(source)
    def fail(*args, **kwargs):
        raise OSError("cannot create link")
    monkeypatch.setattr(sharing, "_make_link", fail)
    with pytest.raises(OSError):
        migration.migrate_legacy(source, target)
    assert manifest.is_file()
    assert not list(source.parent.glob("models.localai-backup-*"))


def test_registry_replacement_is_atomic_and_preserves_conflicts(tmp_path):
    source, target = tmp_path / "old", tmp_path / "shared"
    target.mkdir()
    _model(source)
    for root, value in ((source, '{"replace": {"role": "model"}}'), (target, "{}\n")):
        control = root / ".localai"
        control.mkdir()
        (control / "registry.json").write_text(value, encoding="utf-8")
    migration.import_store(source, target, legacy=True)
    registry = target / ".localai" / "registry.json"
    assert json.loads(registry.read_text()) == {"replace": {"role": "model"}}
    registry.write_text('{"other": 1}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="Conflicting file"):
        migration.import_store(source, target, legacy=True)
    assert json.loads(registry.read_text()) == {"other": 1}


def test_linked_manifest_parent_is_refused(tmp_path):
    source, target = tmp_path / "old", tmp_path / "shared"
    target.mkdir()
    _model(source)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (target / "manifests").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(RuntimeError, match="Unsafe model path"):
        migration.import_store(source, target)
    assert not list(elsewhere.iterdir())



def test_newer_manifest_format_is_not_silently_retired(tmp_path, monkeypatch):
    source, target = tmp_path / "old", tmp_path / "shared"
    target.mkdir()
    newer = source / "manifests-v2" / "ollama.com" / "library" / "model" / "latest"
    newer.parent.mkdir(parents=True)
    newer.write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="manifests-v2"):
        migration.migrate_legacy(source, target)
    assert newer.is_file()
    assert not source.is_symlink()
