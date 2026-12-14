"""Read-only GGUF header reader and VRAM estimate for a model already on disk.

The GGUF format (llama.cpp, MIT) starts with a key/value header that names the
architecture and its shape: layer count, attention heads, KV heads, head size.
With the weight file's own size that is enough for the same first-order
estimate llama.cpp-based calculators make (e.g. gguf-parser):

    VRAM ~= weights (+ vision projector) + KV cache(context) + runtime buffer

Only the header is read, never the tensor data; no third-party package, no
network, no GPU. A file that is not GGUF, or whose header is malformed or
outside sane bounds, gives ``None`` and the caller keeps its other estimate.
"""
from __future__ import annotations

import os
import struct
import threading
from pathlib import Path

GIB = 1024 ** 3

#: Ollama's own default context when a model sets none (num_ctx).
DEFAULT_CONTEXT = 4096
#: KV cache element size: llama.cpp / Ollama keep the cache in f16 by default.
KV_BYTES = 2
#: CUDA context, compute graph and scratch buffers beyond weights and KV. It
#: grows a little with model width; this is a deliberately round allowance.
RUNTIME_BASE_GIB = 0.5
RUNTIME_SHARE = 0.05

_MAX_KV = 1_000_000
_MAX_STRING = 16 * 1024 * 1024
_MAX_ARRAY = 50_000_000

# GGUF value types -> struct formats (little-endian).
_SCALARS = {0: '<B', 1: '<b', 2: '<H', 3: '<h', 4: '<I', 5: '<i', 6: '<f',
            7: '<?', 10: '<Q', 11: '<q', 12: '<d'}
_STRING, _ARRAY = 8, 9


class GgufError(ValueError):
    """The file is not a readable GGUF header."""


class _Reader:
    def __init__(self, handle):
        self.handle = handle

    def take(self, size):
        data = self.handle.read(size)
        if len(data) != size:
            raise GgufError('truncated GGUF header')
        return data

    def unpack(self, fmt):
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self):
        size = self.unpack('<Q')
        if size > _MAX_STRING:
            raise GgufError('GGUF string too long')
        return self.take(size).decode('utf-8', errors='replace')

    def value(self, kind, keep):
        if kind in _SCALARS:
            return self.unpack(_SCALARS[kind])
        if kind == _STRING:
            return self.string()
        if kind != _ARRAY:
            raise GgufError('unknown GGUF value type %d' % kind)
        inner, count = self.unpack('<I'), self.unpack('<Q')
        if count > _MAX_ARRAY:
            raise GgufError('GGUF array too long')
        if not keep:
            # Tokenizer vocabularies run to hundreds of thousands of entries;
            # skip them without building Python objects.
            if inner in _SCALARS:
                self.handle.seek(count * struct.calcsize(_SCALARS[inner]), os.SEEK_CUR)
            else:
                for _ in range(count):
                    self.value(inner, False)
            return None
        return [self.value(inner, True) for _ in range(count)]


def read_metadata(path) -> dict:
    """The GGUF key/value header, without tokenizer arrays (they are skipped)."""
    with open(path, 'rb') as handle:
        reader = _Reader(handle)
        if reader.take(4) != b'GGUF':
            raise GgufError('not a GGUF file')
        version = reader.unpack('<I')
        if version not in (2, 3):
            raise GgufError('unsupported GGUF version %d' % version)
        reader.unpack('<Q')                       # tensor count
        count = reader.unpack('<Q')
        if count > _MAX_KV:
            raise GgufError('too many GGUF keys')
        meta = {}
        for _ in range(count):
            key = reader.string()
            kind = reader.unpack('<I')
            # Per-layer arrays (head_count_kv on some architectures) are small
            # and needed; tokenizer.* arrays are large and are not.
            meta[key] = reader.value(kind, keep=not key.startswith('tokenizer.'))
        return meta


def _number(value, *, reduce=max):
    """A scalar, or one value standing for a per-layer array."""
    if isinstance(value, list):
        values = [item for item in value if isinstance(item, (int, float))]
        return reduce(values) if values else None
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def shape(meta: dict) -> dict:
    """Architecture numbers the KV estimate needs, or GgufError."""
    arch = meta.get('general.architecture')
    if not isinstance(arch, str) or not arch:
        raise GgufError('GGUF header names no architecture')
    get = lambda name, **kw: _number(meta.get(arch + '.' + name), **kw)
    layers = get('block_count')
    heads = get('attention.head_count')
    embedding = get('embedding_length')
    if not layers or not heads or not embedding:
        raise GgufError('GGUF header lacks layer/head sizes')
    kv_heads = get('attention.head_count_kv') or heads
    head_dim = embedding / heads
    key_len = get('attention.key_length') or head_dim
    value_len = get('attention.value_length') or head_dim
    return {'architecture': arch, 'layers': int(layers), 'kv_heads': float(kv_heads),
            'key_length': float(key_len), 'value_length': float(value_len),
            'context_length': int(get('context_length') or 0)}


def kv_cache_bytes(info: dict, context: int) -> float:
    """f16 K and V for every layer at ``context`` tokens.

    Sliding-window layers (Gemma, some Mistral) would keep less; counting them
    in full errs on the side of "may not fit", which is the safe side here.
    """
    per_token = info['kv_heads'] * (info['key_length'] + info['value_length']) * KV_BYTES
    return info['layers'] * context * per_token


def estimate(weights_bytes: int, meta: dict, *, context=None, extra_bytes=0) -> dict:
    """VRAM to run a model fully on the GPU, broken down by part (GiB).

    The result keeps the per-token KV size, so ``at_context`` can answer for
    another context length without reading the file again.
    """
    info = shape(meta)
    weights = (int(weights_bytes) + int(extra_bytes)) / GIB
    return at_context({
        'weights_gib': weights,
        'runtime_gib': RUNTIME_BASE_GIB + RUNTIME_SHARE * weights,
        'kv_bytes_per_token': kv_cache_bytes(info, 1),
        'max_context': info['context_length'],
        'architecture': info['architecture'],
    }, context)


def at_context(parts: dict, context=None) -> dict:
    """The same model's estimate at ``context`` tokens (capped at its maximum)."""
    wanted = int(context or DEFAULT_CONTEXT)
    if parts.get('max_context'):
        wanted = min(wanted, int(parts['max_context']))
    kv = parts['kv_bytes_per_token'] * wanted / GIB
    return dict(parts, kv_gib=kv, context=wanted,
                need_gib=parts['weights_gib'] + kv + parts['runtime_gib'])


_CACHE: dict[tuple, dict] = {}
_LOCK = threading.Lock()


def cached_metadata(path) -> dict:
    """read_metadata, remembered per (path, size, mtime) so a refresh is free."""
    path = Path(path)
    info = path.stat()
    key = (str(path), info.st_size, info.st_mtime_ns)
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    meta = read_metadata(path)
    with _LOCK:
        _CACHE[key] = meta
    return meta


__all__ = ['GgufError', 'read_metadata', 'shape', 'kv_cache_bytes', 'estimate', 'at_context',
           'cached_metadata', 'DEFAULT_CONTEXT']
