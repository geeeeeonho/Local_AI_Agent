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
