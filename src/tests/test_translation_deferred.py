"""Deterministic mid-file stalls. Measure calls, never assume a particular GPU speed."""
import json
import pytest

from integrations.ollama.client import OutputLimitError, ReasoningLoopError
from services.tools import translation as tr, translation_metrics as costs
from services.tools.translation_memory import TranslationMemory, update_rolling
from test_translation_speed import Model, _client, _numbered, _service


class MiddleFailure(Model):
    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.requests = []

    def chat(self, name, messages, **kwargs):
        raw = messages[-1]['content']
        if raw.startswith('TRANSLATE_SINGLE:'):
            line = raw.splitlines()[-1]
            self.requests.append(([int(line.split()[1])], False))
            return json.dumps({'translation': line.replace('Sato', '사또').replace('smiled.', '웃었다.')})
        rows = json.loads(raw).get('items', [])
        if rows:
            ids = [r['id'] for r in rows]
            self.requests.append((ids, kwargs['think']))
            if any(20 <= i < 40 for i in ids):
                if self.mode == 'timeout' and len(rows) > 1:
                    raise TimeoutError
                if self.mode == 'limit':
                    raise OutputLimitError
                if self.mode == 'loop' and kwargs['think']:
                    raise ReasoningLoopError
                if self.mode == 'format' or (self.mode == 'array' and len(rows) > 1):
                    return '{}'
                count = {'one': 1, 'five': 5, 'all': 20}.get(self.mode, 0)
                self.stubborn.update(r['text'] for r in rows if 20 <= r['id'] < 20+count)
        return super().chat(name, messages, **kwargs)


@pytest.mark.parametrize('mode,cap', [
    ('ok', 3), ('one', 5), ('five', 9), ('all', 25), ('format', 25),
    ('array', 25), ('limit', 25), ('timeout', 25), ('loop', 5),
])
def test_later_text_precedes_recovery_and_every_line_survives(tmp_path, mode, cap):
    model = MiddleFailure(mode)
    updates, activities, phases = [], [], []

    def progress(done, total):
        updates.append((done, len(model.requests)))

    progress.on_activity = lambda *args: activities.append(args)
    r = _service(tmp_path, model, audit_think=False).translate_file(
        _numbered(tmp_path, 60), model='m:1', source_language='English', keep_failed=True,
        precise=mode == 'loop', progress=progress,
        phase=lambda key, *_: phases.append((key, len(model.requests))))
    assert r.text == ''.join(f'사또 {i} 웃었다.\n' for i in range(60))
    assert not r.kept_lines and not r.audit
    assert updates[-1][0] == 60 and updates == sorted(updates)
    assert max(b[1]-a[1] for a, b in zip(updates, updates[1:])) <= 2
    assert len(model.requests) <= cap
    if mode != 'ok':
        first = next(n for key, n in phases if key == 'recovery')
        assert [i for ids, _ in model.requests[:first] for i in ids] == list(range(60))
        assert all(20 <= i < 40 for ids, _ in model.requests[first:] for i in ids)
        assert any(attempt for _, _, attempt, _ in activities)
    if mode == 'loop':
        assert [think for _, think in model.requests[:4]] == [True, True, False, False]


def test_cancel_between_passes_only_reopens_unfinished_lines(tmp_path):
    path = _numbered(tmp_path, 60)
    model = MiddleFailure('five')
    with pytest.raises(InterruptedError):
        _service(tmp_path, model).translate_file(
            path, model='m:1', partial=True, cancelled=lambda: len(model.requests) == 3)
    resumed = MiddleFailure('ok')
    result = _service(tmp_path, resumed).translate_file(path, model='m:1')
    assert result.resumed_units == 55
    assert resumed.requests == [(list(range(20, 25)), False)]
    assert result.text.count('웃었다.') == 60


def test_repeated_reasoning_stops_early_but_dialogue_is_preserved():
    paragraph = 'I must review the requested vocabulary carefully before making the same decision again. '
    stream = [{'message': {'thinking': paragraph}} for _ in range(10)]
    with pytest.raises(ReasoningLoopError):
        tr._CountedClient(_client([stream])).chat('m', [], think=True)
    dialogue = [{'message': {'content': paragraph}} for _ in range(4)] + [{'done': True}]
    assert tr._CountedClient(_client([dialogue])).chat('m', []) == paragraph*4


def test_time_and_request_limits_are_independent(monkeypatch):
    now = [0.]
    monkeypatch.setattr(costs, 'monotonic', lambda: now[0])
    metrics = costs.TranslationMetrics()
    with metrics.batch(2):
        stats = costs.RequestStats(metrics, 'translate', [0])
        stats.begin_http()
        now[0] = 89
        assert stats.read_timeout() == 1
        stats.observe('content', 1000)
        assert stats.read_timeout() == 180
        now[0] = 269
        with pytest.raises(TimeoutError):
            stats.read_timeout()
        now[0] = 271
        with pytest.raises(costs.BudgetExceeded):
            metrics.charge([0])
    with metrics.batch(2):
        for _ in range(4):
            metrics.charge([1])
        with pytest.raises(costs.BudgetExceeded):
            metrics.charge([1])
    assert metrics.deadline is None


def test_summary_timeout_preserves_prior_context(monkeypatch):
    now = [0.]
    monkeypatch.setattr(costs, 'monotonic', lambda: now[0])
    stats = costs.RequestStats(costs.TranslationMetrics(), 'summary', [])
    stats.begin_http()

    class Slow:
        def chat(self, *args, **kwargs):
            now[0] = 46
            stats.read_timeout()

    memory = TranslationMemory(rolling='previous chapter', since_rollup=40000)
    update_rolling(Slow(), 'm', memory, [('Hello', '안녕')])
    assert memory.rolling == 'previous chapter' and memory.since_rollup == 0


def test_real_client_stops_repeated_thinking_before_the_reply(monkeypatch):
    import io
    from integrations.ollama.client import OllamaClient
    sentence = "I should check this terminology once more because the spelling may be ambiguous. "
    raw = (json.dumps({'message': {'thinking': sentence}}) + '\n').encode()

    class Stream(io.BytesIO):
        lines = 0

        def readline(self, *args):
            self.lines += 1
            return super().readline(*args)

    stream = Stream(raw*40)
    client = OllamaClient()
    monkeypatch.setattr(client, '_open', lambda *_: stream)
    with pytest.raises(ReasoningLoopError):
        tr._CountedClient(client).chat('m', [], think=True)
    assert stream.lines <= 6


def test_transport_timeout_before_headers_is_deferred(monkeypatch):
    import urllib.error
    from integrations.ollama.client import OllamaClient
    client = OllamaClient(timeout=600)
    seen = []

    def no_headers(request, timeout):
        seen.append(timeout)
        raise urllib.error.URLError(TimeoutError('no response'))

    monkeypatch.setattr(client, '_open', no_headers)
    counted = tr._CountedClient(client)
    counted.metrics.stage = 'translate'
    with pytest.raises(TimeoutError):
        counted.chat('m', [])
    assert len(seen) == 1 and 0 < seen[0] <= costs.FIRST_TOKEN_SECONDS


def test_no_future_summary_in_deferred_context(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, 'ROLLUP_EVERY', 10)
    summaries = []

    class Story(MiddleFailure):
        def chat(self, name, messages, **kwargs):
            raw = messages[-1]['content']
            if not raw.startswith('TRANSLATE_SINGLE:'):
                data = json.loads(raw)
                if 'recent_translation' in data:
                    summaries.append(len(summaries)+1)
                    return json.dumps({'summary': f'chapter {summaries[-1]}'})
                if 'items' in data and data['items'][0]['id']==20:
                    assert json.loads(data['document_memory'])['story_so_far'] == 'chapter 1'
            return super().chat(name, messages, **kwargs)

    r = _service(tmp_path, Story('one')).translate_file(_numbered(tmp_path, 60), model='m:1')
    assert summaries == [1, 2] and not r.kept_lines


def test_optional_timeout_keeps_body_and_cancel_still_propagates(tmp_path):
    class SlowPlan(Model):
        def chat(self, name, messages, **options):
            if 'distributed_samples' in messages[-1]['content']:
                raise TimeoutError('planning')
            return super().chat(name, messages, **options)

    result = _service(tmp_path, SlowPlan()).translate_file(_numbered(tmp_path, 4), model='m:1')
    assert result.text.count('웃었다.') == 4
    assert not result.kept_lines

    class SlowNames:
        def chat(self, *args, **kwargs):
            raise TimeoutError('names')

    class CancelNames:
        def chat(self, *args, **kwargs):
            raise InterruptedError('cancelled')

    args = ('m', ['佐藤'], TranslationMemory(), '한국어')
    assert tr._translate_names(SlowNames(), *args) == {}
    with pytest.raises(InterruptedError):
        tr._translate_names(CancelNames(), *args)


def test_recent_context_scans_deferred_gaps_once_without_future_rows():
    class Saved(dict):
        probes = 0

        def __contains__(self, key):
            self.probes += 1
            return super().__contains__(key)

    units = [tr.Piece(i, f'line {i}', '') for i in range(1000)]
    saved = Saved({0: 'first', 100: 'resumed', 998: 'later'})
    history = tr._ForwardContext()
    for start in range(0, len(units), 4):
        assert history.recent(units, saved, start) == tr._recent(units, dict(saved), start)
        if start == 32:
            saved[start] = 'new'
    assert saved.probes <= len(units)
    assert history.recent(units, saved, 4) == tr._recent(units, saved, 4)
