"""Conservative offline import of the old managed and current-account stores.

Copy verified content, publish manifests last, never overwrite conflicting tags,
and keep originals as inactive backups. No elevation or private record access.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import uuid4

from . import sharing

_BLOB = re.compile(r"sha256-[0-9a-f]{64}\Z")


def _regular(path, *, directory=False):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & 0x400 or
            not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
        raise RuntimeError("Unsafe model path: " + str(path))
    return info


def _directory(path):
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
    _regular(path, directory=True)


def _hash(path):
    _regular(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _publish(source, dest, digest):
    _directory(dest.parent)
    if dest.exists() or dest.is_symlink():
        if _hash(dest) != digest:
            raise RuntimeError("Conflicting file: " + str(dest))
        return
    # No hardlinks from user-controlled files into the protected store.
    fd, name = tempfile.mkstemp(prefix=".localai-import-", dir=dest.parent)
    temp = Path(name)
    try:
        check = hashlib.sha256()
        with os.fdopen(fd, "wb") as target, source.open("rb") as stream:
            while chunk := stream.read(4 * 1024 * 1024):
                target.write(chunk)
                check.update(chunk)
            target.flush()
            os.fsync(target.fileno())
        if check.hexdigest() != digest:
            raise RuntimeError("Source changed during import: " + str(source))
        if dest.exists():
            if _hash(dest) != digest:
                raise RuntimeError("Conflicting file: " + str(dest))
        elif os.name == "nt":
            # Windows rename fails if destination exists.
            temp.rename(dest)
        else:
            os.link(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def _tree_files(root):
    _regular(root, directory=True)
    for item in sorted(root.iterdir()):
        info = item.lstat()
        if stat.S_ISDIR(info.st_mode):
            _regular(item, directory=True)
            yield from _tree_files(item)
        else:
            _regular(item)
            yield item


def _safe_parents(root, dest):
    for parent in reversed(dest.parent.relative_to(root).parents):
        _directory(root / parent)
    _directory(dest.parent)


def import_store(source, target, *, legacy=False):
    """Import complete models only. Leave source intact on every failure."""
    from launcher.models import model_index
    source, target = Path(source), Path(target)
    _regular(source, directory=True)
    _regular(target, directory=True)
    if source.resolve() == target.resolve():
        return
    manifests = source / "manifests"
    problems = []
    records = model_index._manifest_records(source, problems) if manifests.exists() else []
    if problems:
        raise RuntimeError("Invalid manifest: " + str(problems[0]))
    blobs, metadata = {}, {}
    for record in records:
        rel = Path(record["manifest"])
        src, dst = source / rel, target / rel
        digest = _hash(src)
        if dst.exists() or dst.is_symlink():
            _safe_parents(target, dst)
            if _hash(dst) != digest:
                raise RuntimeError("Conflicting model tag: " + record["name"])
        metadata[rel] = digest
        for layer in record["layers"]:
            name = layer["file_name"]
            if not _BLOB.fullmatch(name):
                raise RuntimeError("Invalid blob name: " + name)
            size = layer["size_bytes"]
            if name in blobs and blobs[name] != size:
                raise RuntimeError("Conflicting blob size: " + name)
            blobs[name] = size
    if blobs:
        _regular(source / "blobs", directory=True)
        _directory(target / "blobs")
    # Validate all referenced source blobs; deduplicate by SHA-256.
    for name, size in blobs.items():
        src, dst = source / "blobs" / name, target / "blobs" / name
        if _regular(src).st_size != size:
            raise RuntimeError("Incomplete blob: " + name)
        _publish(src, dst, name[7:])
        if dst.stat().st_size != size:
            raise RuntimeError("Unexpected blob size: " + name)
    if legacy:
        # Speech weights and role registry are also machine-wide; preserve
        # their contents. Derived indexes and locks can be rebuilt.
        speech = source / "speech"
        extra = list(_tree_files(speech)) if speech.exists() else []
        registry = source / ".localai" / "registry.json"
        if registry.exists():
            _regular(registry.parent, directory=True)
            extra.append(registry)
        for src in extra:
            dst = target / src.relative_to(source)
            _safe_parents(target, dst)
            if src == registry and dst.exists() and _hash(dst) == hashlib.sha256(b"{}\n").hexdigest():
                # Preserve the empty generated registry in the inactive
                # legacy backup; never replace a nonempty new registry.
                dst.unlink()
            _publish(src, dst, _hash(src))
    for rel, digest in metadata.items():
        dst = target / rel
        _safe_parents(target, dst)
        _publish(source / rel, dst, digest)


def migrate_profile(home, target, *, legacy_store=None):
    """Retire a verified private store, then make its default path a junction."""
    home, target = Path(home), Path(target)
    source = home / ".ollama" / "models"
    if sharing._is_link(source):
        linked = sharing._link_target(source)
        if sharing._same_folder(linked, target):
            return sharing.ALREADY_LINKED
        if legacy_store is None or not sharing._same_folder(linked, legacy_store):
            return sharing.OTHER_LINK
        # Only retarget our previous managed-store junction.
        if os.name == "nt" and not source.is_symlink():
            source.rmdir()
        else:
            source.unlink()
        try:
            sharing._make_link(source, target)
        except OSError:
            sharing._make_link(source, Path(legacy_store))
            raise
        return sharing.LINKED
    status = sharing.link_profile_store(home, target)
    if status != sharing.HOLDS_MODELS:
        return status
    import_store(source, target)
    backup = source.with_name("models.localai-backup-" + uuid4().hex[:12])
    source.rename(backup)
    try:
        sharing._make_link(source, target)
    except OSError:
        backup.rename(source)
        raise
    return sharing.LINKED
