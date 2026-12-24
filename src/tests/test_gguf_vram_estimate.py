"""VRAM estimate from a model's own GGUF header (weights + KV cache + buffer).

The same first-order formula as llama.cpp-based calculators such as
gguf-parser, read without third-party packages and without touching tensors.
"""
import hashlib
import json

import pytest

from core.models import gguf
from services.models.advisor import fit_for, with_local
from gguf_fixture import write_gguf, llama_meta


def test_header_is_read_and_tokenizer_arrays_are_skipped(tmp_path):
    path = write_gguf(tmp_path / 'm.gguf', llama_meta(vocab=5000))
    meta = gguf.read_metadata(path)
    assert meta['general.architecture'] == 'llama'
    assert meta['llama.block_count'] == 32
    assert meta['tokenizer.ggml.tokens'] is None          # skipped, not built


def test_llama3_8b_kv_cache_matches_the_known_figure(tmp_path):
    # Llama 3 8B: 32 layers, 8 KV heads x 128 dims, f16 -> 128 KiB per token.
    meta = gguf.read_metadata(write_gguf(tmp_path / 'm.gguf', llama_meta()))
    parts = gguf.estimate(int(4.9 * gguf.GIB), meta, context=8192)
    assert parts['kv_gib'] == pytest.approx(1.0)
    assert parts['need_gib'] == pytest.approx(parts['weights_gib'] + 1.0 + parts['runtime_gib'])
    assert parts['context'] == 8192


def test_another_context_needs_no_second_read(tmp_path):
    meta = gguf.read_metadata(write_gguf(tmp_path / 'm.gguf', llama_meta(context=16384)))
    parts = gguf.estimate(gguf.GIB, meta)
    assert parts['context'] == gguf.DEFAULT_CONTEXT
    longer = gguf.at_context(parts, 32768)
    assert longer['context'] == 16384                      # capped at the model's maximum
    assert longer['kv_gib'] == pytest.approx(parts['kv_gib'] * 4)


def test_per_layer_kv_heads_are_added_up(tmp_path):
    meta = llama_meta(kv_heads=8)
    meta['llama.attention.head_count_kv'] = [4] * 16 + [8] * 16
    parts = gguf.estimate(gguf.GIB, gguf.read_metadata(write_gguf(tmp_path / 'm.gguf', meta)),
                          context=8192)
    assert parts['kv_gib'] == pytest.approx(0.75)


# Cache sizes (MiB, f16) that llama.cpp itself printed when Ollama 0.40 loaded
# these models; the headers below hold the same numbers as the real files.
MEASURED = {
    # 40 window layers + 8 whole-context layers with a single KV head. Measured
    # in q8_0 (340 + 68 and 340 + 136), converted to f16.
    'gemma4-12b': (llama_meta('gemma4', 48, 16, [8, 8, 8, 8, 8, 1] * 8, 3840, 262144), {
        'attention.key_length': 512, 'attention.value_length': 512,
        'attention.key_length_swa': 256, 'attention.value_length_swa': 256,
        'attention.sliding_window': 1024, 'attention.shared_kv_layers': 0,
        'attention.sliding_window_pattern': [True] * 5 + [False],
    }, {8192: 768, 16384: 896}),
    # The last 18 layers read the cache of earlier ones.
    'gemma4-e4b': (llama_meta('gemma4', 42, 8, 2, 2560, 131072), {
        'attention.key_length': 512, 'attention.value_length': 512,
        'attention.key_length_swa': 256, 'attention.value_length_swa': 256,
        'attention.sliding_window': 512, 'attention.shared_kv_layers': 18,
        'attention.sliding_window_pattern': [True] * 5 + [False],
    }, {16384: 256 + 60}),
    # The header names a window but not which layers use it.
    'gemma3-1b': (llama_meta('gemma3', 26, 4, 1, 1152, 32768), {
        'attention.key_length': 256, 'attention.value_length': 256,
        'attention.sliding_window': 512,
    }, {16384: 64 + 33}),
    # Three of four layers are recurrent and keep a state of fixed size.
    'qwen35-4b': (llama_meta('qwen35', 32, 16, 4, 2560, 262144), {
        'attention.key_length': 256, 'attention.value_length': 256,
        'full_attention_interval': 4, 'ssm.conv_kernel': 4, 'ssm.state_size': 128,
        'ssm.group_count': 16, 'ssm.inner_size': 4096,
    }, {4096: 128 + 50.25, 16384: 512 + 50.25}),
}


@pytest.mark.parametrize('name', MEASURED)
def test_kv_cache_matches_what_the_engine_allocates(tmp_path, name):
    base, extra, measured = MEASURED[name]
    arch, meta = base['general.architecture'], dict(base)
    for key, value in extra.items():
        if isinstance(value, list):
            value = value * (base[arch + '.block_count'] // len(value))
        meta[arch + '.' + key] = value
    header = gguf.read_metadata(write_gguf(tmp_path / 'm.gguf', meta))
    parts = gguf.estimate(gguf.GIB, header)
    for context, mib in measured.items():
        assert gguf.at_context(parts, context)['kv_gib'] * 1024 == pytest.approx(mib)


def test_window_layers_without_a_known_pattern_count_in_full(tmp_path):
    meta = llama_meta()
    meta['llama.attention.sliding_window'] = 1024
    parts = gguf.estimate(gguf.GIB, gguf.read_metadata(write_gguf(tmp_path / 'm.gguf', meta)),
                          context=8192)
    assert parts['kv_gib'] == pytest.approx(1.0)


def test_per_layer_array_shorter_than_the_model_is_an_error():
    meta = llama_meta(kv_heads=[8] * 4)
    with pytest.raises(gguf.GgufError):
        gguf.shape(meta)


@pytest.mark.parametrize('payload', [b'', b'GGU', b'NOPE' + b'\0' * 64,
                                     b'GGUF' + (9).to_bytes(4, 'little') + b'\0' * 16])
def test_not_gguf_is_an_error_not_a_crash(tmp_path, payload):
    path = tmp_path / 'x.bin'
    path.write_bytes(payload)
    with pytest.raises(gguf.GgufError):
        gguf.read_metadata(path)


def test_truncated_header_is_an_error(tmp_path):
    path = write_gguf(tmp_path / 'm.gguf', llama_meta())
    path.write_bytes(path.read_bytes()[:60])
    with pytest.raises(gguf.GgufError):
        gguf.read_metadata(path)


def test_header_without_shape_is_an_error(tmp_path):
    meta = gguf.read_metadata(write_gguf(tmp_path / 'm.gguf', {'general.architecture': 'llama'}))
    with pytest.raises(gguf.GgufError):
        gguf.estimate(1, meta)


def test_local_estimate_wins_over_llmfit_and_catalogue(tmp_path):
    meta = gguf.read_metadata(write_gguf(tmp_path / 'm.gguf', llama_meta()))
    local = gguf.estimate(int(4.9 * gguf.GIB), meta)
    catalogue = fit_for('m:latest', 11.0)
    merged = with_local(catalogue, local, 8192)
    assert merged['source'] == 'gguf' and merged['context'] == 8192
    assert merged['need_gib'] == pytest.approx(local['weights_gib'] + 1.0 + local['runtime_gib'])
    assert with_local(catalogue, None) is catalogue


# ── store integration ─────────────────────────────────────────────────────
def install(model_dir, name, meta, *, size=4096, params=None, truncate=False):
    blobs = model_dir / 'blobs'
    blobs.mkdir(parents=True, exist_ok=True)
    data = write_gguf(model_dir / 'tmp.gguf', meta, total_size=size).read_bytes()
    (model_dir / 'tmp.gguf').unlink()
    digest = hashlib.sha256(data).hexdigest()
    (blobs / ('sha256-' + digest)).write_bytes(data[:100] if truncate else data)
    layers = [{'digest': 'sha256:' + digest, 'size': len(data),
               'mediaType': 'application/vnd.ollama.image.model'}]
    if params is not None:
        raw = json.dumps(params).encode()
        pd = hashlib.sha256(raw).hexdigest()
        (blobs / ('sha256-' + pd)).write_bytes(raw)
        layers.append({'digest': 'sha256:' + pd, 'size': len(raw),
                       'mediaType': 'application/vnd.ollama.image.params'})
    folder = model_dir / 'manifests' / 'registry.ollama.ai' / 'library' / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'latest').write_text(json.dumps({'layers': layers}))
    return name + ':latest'


@pytest.fixture
def services(tmp_path):
    from test_desktop_services import make
    svc, _backend = make(tmp_path)
    yield svc
    svc.close()


def test_store_models_get_estimates_from_their_files(services):
    tag = install(services.model_dir, 'mine', llama_meta(), params={'num_ctx': 8192})
    broken = install(services.model_dir, 'half', llama_meta(layers=16), truncate=True)
    local = services.models.local_gpu_estimates()
    assert tag in local and broken not in local
    assert local[tag]['model_context'] == 8192
    assert local[tag]['kv_gib'] == pytest.approx(1.0)


def test_snapshot_without_gpu_still_describes_installed_models(services, monkeypatch):
    import core.gpu_memory
    monkeypatch.setattr(core.gpu_memory, 'detect_gpu_memory', lambda *a, **k: None)
    tag = install(services.model_dir, 'outside-catalogue', llama_meta())
    snapshot = services.models.gpu_advisor_snapshot()
    assert snapshot['gpu'] is None
    assert snapshot['estimates'][tag]['source'] == 'gguf'


def test_models_view_preferences_round_trip(services):
    services.settings.set_models_view_preferences(
        {'side_width': 380, 'context': 16384, 'junk': 'x', 'side_width_typo': 1})
    assert services.settings.models_view_preferences() == {'side_width': 380, 'context': 16384}
