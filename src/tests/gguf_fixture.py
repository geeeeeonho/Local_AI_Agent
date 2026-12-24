"""Write minimal GGUF files (header only plus padding) for estimator tests."""
import struct


def _string(text):
    data = text.encode('utf-8')
    return struct.pack('<Q', len(data)) + data


def _value(value):
    if isinstance(value, bool):
        return struct.pack('<I', 7) + struct.pack('<?', value)
    if isinstance(value, int):
        return struct.pack('<I', 4) + struct.pack('<I', value)
    if isinstance(value, float):
        return struct.pack('<I', 6) + struct.pack('<f', value)
    if isinstance(value, str):
        return struct.pack('<I', 8) + _string(value)
    if isinstance(value, list):
        if value and isinstance(value[0], str):
            body = b''.join(_string(item) for item in value)
            return struct.pack('<I', 9) + struct.pack('<IQ', 8, len(value)) + body
        if value and isinstance(value[0], bool):
            body = b''.join(struct.pack('<?', item) for item in value)
            return struct.pack('<I', 9) + struct.pack('<IQ', 7, len(value)) + body
        body = b''.join(struct.pack('<I', item) for item in value)
        return struct.pack('<I', 9) + struct.pack('<IQ', 4, len(value)) + body
    raise TypeError(value)


def write_gguf(path, meta, *, total_size=None, version=3):
    header = b'GGUF' + struct.pack('<IQQ', version, 0, len(meta))
    for key, value in meta.items():
        header += _string(key) + _value(value)
    if total_size is not None and total_size > len(header):
        header += b'\0' * (total_size - len(header))
    path.write_bytes(header)
    return path


def llama_meta(arch='llama', layers=32, heads=32, kv_heads=8, embedding=4096,
               context=131072, vocab=1000):
    return {
        'general.architecture': arch,
        arch + '.block_count': layers,
        arch + '.attention.head_count': heads,
        arch + '.attention.head_count_kv': kv_heads,
        arch + '.embedding_length': embedding,
        arch + '.context_length': context,
        'tokenizer.ggml.tokens': ['t%d' % i for i in range(vocab)],
        'tokenizer.ggml.token_type': [1] * vocab,
    }
