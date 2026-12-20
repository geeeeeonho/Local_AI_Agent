"""Conservative offline import of the old managed and current-account stores.

Copy verified content, publish manifests last, never overwrite conflicting tags,
and keep originals as inactive backups. No elevation or private record access.
"""
from __future__ import annotations

import hashlib
import json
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


def _publish(source, dest, digest, *, staging, replace_empty=False):
    _regular(source)
    _directory(dest.parent)
    existing = None
    if dest.exists() or dest.is_symlink():
        existing = _hash(dest)
        if existing == digest:
            return
        if not replace_empty or existing != hashlib.sha256(b"{}\n").hexdigest():
            raise RuntimeError("Conflicting file: " + str(dest))
    # No hardlinks from user-controlled files into the protected store.
    fd, name = tempfile.mkstemp(prefix="import-", dir=staging)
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
        if existing is not None:
            if _hash(dest) != existing:
                raise RuntimeError("Registry changed during import: " + str(dest))
            os.replace(temp, dest)
        elif dest.exists() or dest.is_symlink():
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
    # The existing inventory understands Ollama's legacy named manifests.
    # Do not silently hide a newer manifest tree behind a compatibility link.
    v2 = source / "manifests-v2"
    if os.path.lexists(v2) and next(iter(_tree_files(v2)), None) is not None:
        raise RuntimeError("Newer Ollama manifests-v2 require a compatible migration; source preserved.")
    staging = target / ".localai" / "import-staging"
    _safe_parents(target, staging / "file")
    manifests = source / "manifests"
    if os.path.lexists(manifests):
        _regular(manifests, directory=True)
    problems = []
    records = model_index._manifest_records(source, problems) if manifests.exists() else []
    if problems:
        raise RuntimeError("Invalid manifest: " + str(problems[0]))
    blobs, metadata = {}, {}
    for record in records:
        rel = Path(record["manifest"])
        src, dst = source / rel, target / rel
        info = _regular(src)
        payload = model_index._read_manifest(src, info)
        if payload != record["data"]:
            raise RuntimeError("Manifest changed during import: " + str(src))
        # Bind the verified bytes to the layer references before publication.
        raw = src.read_bytes()
        if len(raw) > model_index._MAX_MANIFEST_BYTES or json.loads(raw) != payload:
            raise RuntimeError("Manifest changed during import: " + str(src))
        digest = hashlib.sha256(raw).hexdigest()
        _safe_parents(target, dst)
        if dst.exists() or dst.is_symlink():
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
        _publish(src, dst, name[7:], staging=staging)
        if dst.stat().st_size != size:
            raise RuntimeError("Unexpected blob size: " + name)
    if legacy:
        # Speech weights and role registry are also machine-wide; preserve
        # their contents. Derived indexes and locks can be rebuilt.
        speech = source / "speech"
        extra = list(_tree_files(speech)) if os.path.lexists(speech) else []
        registry = source / ".localai" / "registry.json"
        if os.path.lexists(registry):
            _regular(registry.parent, directory=True)
            extra.append(registry)
        for src in extra:
            dst = target / src.relative_to(source)
            _safe_parents(target, dst)
            digest = _hash(src)
            if (src == registry and digest == hashlib.sha256(b"{}\n").hexdigest()
                    and os.path.lexists(dst)):
                _regular(dst)
                continue
            _publish(src, dst, digest, staging=staging,
                     replace_empty=(src == registry))
    for rel, digest in metadata.items():
        dst = target / rel
        _safe_parents(target, dst)
        _publish(source / rel, dst, digest, staging=staging)


def points_to(source, target):
    """Accept only a link to the exact intended store, not an arbitrary chain."""
    return (sharing._is_link(Path(source)) and
            sharing._same_folder(sharing._link_target(Path(source)), target))


def _retire_and_link(source, target):
    """Rename originals, install the alias, roll back if link creation fails."""
    backup = source.with_name("models.localai-backup-" + uuid4().hex[:12])
    source.rename(backup)
    try:
        sharing._make_link(source, target)
    except OSError:
        backup.rename(source)
        raise


def migrate_legacy(source, target, *, before_retire=None):
    """Keep the old machine path as a compatibility junction for every account."""
    source, target = Path(source), Path(target)
    _regular(target, directory=True)
    if sharing._is_link(source):
        if points_to(source, target):
            return sharing.ALREADY_LINKED
        raise RuntimeError("Unexpected legacy store link: " + str(source))
    if os.path.lexists(source):
        import_store(source, target, legacy=True)
        if before_retire is not None:
            before_retire()
        _retire_and_link(source, target)
    else:
        sharing._make_link(source, target)
    return sharing.LINKED


def profile_needs_import(home):
    """Do not mistake an unreadable or linked directory for an empty store."""
    parent = Path(home) / ".ollama"
    if os.path.lexists(parent):
        _regular(parent, directory=True)
    source = parent / "models"
    if sharing._is_link(source) or not os.path.lexists(source):
        return False
    return next(iter(_tree_files(source)), None) is not None


def connect_profile_only(home, target, *, legacy_store=None):
    """Connect a missing/empty folder; never copy or rename populated stores."""
    home, target = Path(home), Path(target)
    source = home / ".ollama" / "models"
    if os.path.lexists(source.parent):
        _regular(source.parent, directory=True)
    if sharing._is_link(source):
        if points_to(source, target):
            return sharing.ALREADY_LINKED
        if legacy_store is not None and points_to(source, legacy_store):
            if points_to(legacy_store, target):
                return sharing.ALREADY_LINKED
            return sharing.HOLDS_MODELS
        return sharing.OTHER_LINK
    if profile_needs_import(home):
        return sharing.HOLDS_MODELS
    return sharing.link_profile_store(home, target)


def migrate_profile(home, target, *, legacy_store=None, before_retire=None):
    """Explicit offline import only. Preserve originals in an inactive backup."""
    status = connect_profile_only(home, target, legacy_store=legacy_store)
    if status != sharing.HOLDS_MODELS:
        return status
    source = Path(home) / ".ollama" / "models"
    # A legacy junction is handled by migrate_legacy, never copied through.
    if sharing._is_link(source):
        return sharing.OTHER_LINK
    import_store(source, target)
    if before_retire is not None:
        before_retire()
    _retire_and_link(source, Path(target))
    return sharing.LINKED
