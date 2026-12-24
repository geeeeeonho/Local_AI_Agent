"""Read-only GGUF header reader and VRAM estimate for a model already on disk.

The GGUF format (llama.cpp, MIT) starts with a key/value header that names the
architecture and its shape: layer count, attention heads, KV heads, head size.
With the weight file's own size that is enough for the same first-order
estimate llama.cpp-based calculators make (e.g. gguf-parser):

    VRAM ~= weights (+ vision projector) + KV cache(context) + runtime buffer

The KV cache is added up layer by layer, because layers of one model can
differ a lot: sliding-window layers stop growing at their window, layers that
share another layer's cache cost nothing, and recurrent layers keep a small
state of fixed size.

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
#: The Ollama this app starts asks for q8_0 (about half), but one started
#: elsewhere, or a model without flash attention, does not; f16 covers both.
KV_BYTES = 2
#: Recurrent layers keep their state in f32.
STATE_BYTES = 4
#: A sliding-window cache holds the window plus one micro-batch, rounded up to
#: a multiple of 256 (llama.cpp llama-kv-cache-iswa.cpp). Ollama runs with
#: micro-batches of up to 1024 tokens.
WINDOW_BATCH = 1024
WINDOW_PAD = 256
#: Every n-th layer attends to the whole context, the others to the window:
#: llama.cpp's own value for architectures whose header may leave it out.
WINDOW_PERIODS = {'gemma2': 2, 'gemma3': 6, 'gemma3n': 5, 'gpt-oss': 2,
                  'cohere2': 4, 'exaone4': 4, 'olmo2': 4}
#: CUDA context, compute graph and scratch buffers beyond weights and KV. It
#: grows a little with model width; this is a deliberately round allowance.
RUNTIME_BASE_GIB = 0.5
RUNTIME_SHARE = 0.05

_MAX_KV = 1_000_000
_MAX_STRING = 16 * 1024 * 1024
_MAX_ARRAY = 50_000_000
_MAX_LAYERS = 10_000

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


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _per_layer(value, layers: int, default=None) -> list:
    """One number per layer from a scalar, or from an array as long as the model."""
    if isinstance(value, list):
        if len(value) < layers:
            raise GgufError('per-layer GGUF array is too short')
        return [_number(item) if _number(item) is not None else default
                for item in value[:layers]]
    number = _number(value)
    return [default if number is None else number] * layers


def _layer_flags(value, layers: int, period) -> list:
    """Which layers are the special kind: a flag per layer, or a period whose
    last layer is the ordinary one. No information means none are."""
    if isinstance(value, list) and len(value) >= layers:
        return [bool(item) for item in value[:layers]]
    period = _number(value) or period
    if not period:
        return [False] * layers
    return [(index + 1) % int(period) != 0 for index in range(layers)]


def shape(meta: dict) -> dict:
    """What the KV cache is made of, from the header, or GgufError.

    ``kv_bytes_per_token`` grows with the context, ``window_bytes_per_token``
    only up to ``window_cells``, and ``state_bytes`` not at all.
    """
    arch = meta.get('general.architecture')
    if not isinstance(arch, str) or not arch:
        raise GgufError('GGUF header names no architecture')
    get = lambda name: meta.get(arch + '.' + name)
    number = lambda name: _number(get(name)) or 0
    layers, embedding = int(number('block_count')), number('embedding_length')
    if not 0 < layers <= _MAX_LAYERS or not embedding:
        raise GgufError('GGUF header lacks layer/head sizes')
    heads = _per_layer(get('attention.head_count'), layers)
    if not any(heads):
        raise GgufError('GGUF header lacks layer/head sizes')
    kv_heads = _per_layer(get('attention.head_count_kv'), layers)

    window = number('attention.sliding_window')
    windowed = _layer_flags(get('attention.sliding_window_pattern') if window else None,
                            layers, WINDOW_PERIODS.get(arch) if window else None)
    recurrent = _layer_flags(get('attention.recurrent_layers'), layers,
                             number('full_attention_interval'))
    # The last layers may reuse the cache of an earlier one; draft (MTP)
    # layers at the end are ordinary attention whatever the pattern says.
    owners = layers - int(number('attention.shared_kv_layers'))
    trunk = layers - int(number('nextn_predict_layers'))

    full = sliding = state = 0.0
    for index in range(max(0, owners)):
        if recurrent[index] and index < trunk:
            state += _state_bytes(number)
            continue
        is_windowed = windowed[index] and index < trunk
        head_dim = embedding / heads[index] if heads[index] else 0
        suffix = '_swa' if is_windowed else ''
        lengths = sum(number('attention.%s_length%s' % (part, suffix))
                      or number('attention.%s_length' % part) or head_dim
                      for part in ('key', 'value'))
        count = heads[index] if kv_heads[index] is None else kv_heads[index]
        size = (count or 0) * lengths * KV_BYTES
        if is_windowed:
            sliding += size
        else:
            full += size
    return {'architecture': arch, 'layers': layers,
            'context_length': int(number('context_length')),
            'kv_bytes_per_token': full, 'window_bytes_per_token': sliding,
            'window_cells': _padded(int(window) + WINDOW_BATCH) if sliding else 0,
            'state_bytes': state}


def _padded(cells: int) -> int:
    return -(-cells // WINDOW_PAD) * WINDOW_PAD


def _state_bytes(number) -> float:
    """A recurrent layer's convolution and state-space memory (Mamba layout)."""
    inner, size = number('ssm.inner_size'), number('ssm.state_size')
    history = max(0, number('ssm.conv_kernel') - 1)
    groups = number('ssm.group_count')
    return (inner * size + history * (inner + 2 * groups * size)) * STATE_BYTES


def kv_cache_bytes(info: dict, context: int) -> float:
    """The whole cache at ``context`` tokens, from the numbers in ``shape``."""
    window = min(_padded(context), info['window_cells'])
    return (info['kv_bytes_per_token'] * context + info['window_bytes_per_token'] * window
            + info['state_bytes'])


def estimate(weights_bytes: int, meta: dict, *, context=None, extra_bytes=0) -> dict:
    """VRAM to run a model fully on the GPU, broken down by part (GiB).

    The result keeps what the KV cache is made of, so ``at_context`` can answer for
    another context length without reading the file again.
    """
    info = shape(meta)
    weights = (int(weights_bytes) + int(extra_bytes)) / GIB
    return at_context({
        'weights_gib': weights,
        'runtime_gib': RUNTIME_BASE_GIB + RUNTIME_SHARE * weights,
        'max_context': info['context_length'],
        **{name: info[name] for name in ('architecture', 'kv_bytes_per_token',
                                         'window_bytes_per_token', 'window_cells',
                                         'state_bytes')},
    }, context)


def at_context(parts: dict, context=None) -> dict:
    """The same model's estimate at ``context`` tokens (capped at its maximum)."""
    wanted = int(context or DEFAULT_CONTEXT)
    if parts.get('max_context'):
        wanted = min(wanted, int(parts['max_context']))
    kv = kv_cache_bytes(parts, wanted) / GIB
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
