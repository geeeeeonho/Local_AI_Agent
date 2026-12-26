"""번역 속도·품질 개선: Ollama 캐시 설정, 문맥 창 크기, 검수에 걸린 줄만 추론, 번역 전 용어 검토, 실측 도구."""
import json

from services.tools import translation
from services.tools.translation import TranslationService, _budget, _job_context


class Inference:
    def ensure_ready(self):
        return 'http://127.0.0.1:11434'

    def local_models(self):
        return ['m:1']


class Model:
    """계획(용어 'Sato'→plan_term), 번역, 용어 검토에 답하는 가짜 모델. 받은 요청을 기록한다.
    stubborn: 이 줄은 추론 없이 물으면 번역하지 않고 원문을 그대로 돌려준다(검수에 걸리게)."""
    def __init__(self, plan_term='사또', suggestion='사토', stubborn=()):
        self.plan_term, self.suggestion, self.stubborn = plan_term, suggestion, set(stubborn)
        self.calls = []

    def chat(self, name, messages, **kwargs):
        data = json.loads(messages[-1]['content'])
        kind = 'review' if 'review' in data else 'translate' if 'items' in data else \
            'plan' if 'distributed_samples' in data else 'other'
        self.calls.append((kind, kwargs, data))
        if kind == 'plan':
            return json.dumps({'summary': 'story', 'style': 'plain', 'terms': {'Sato': self.plan_term},
                               'speakers': {}}, ensure_ascii=False)
        if kind == 'review':
            return json.dumps({'reviews': [{'source': 'Sato', 'suggestion': self.suggestion,
                                            'reason': '원어 발음'}]}, ensure_ascii=False)
        if kind != 'translate':
            return '{}'
        terms = json.loads(data['document_memory']).get('terminology', {})
        out = []
        for row in data['items']:
            text = row['text']
            if text in self.stubborn and not kwargs.get('think'):
                out.append({'id': row['id'], 'text': text})
                continue
            text = text.replace('Sato', terms.get('Sato', '사토')).replace('smiled.', '웃었다.')
            text = text.replace('left.', '떠났다.').replace('The sky is blue.', '하늘이 파랗다.')
            out.append({'id': row['id'], 'text': text})
        return json.dumps({'translations': out, 'new_terms': {}}, ensure_ascii=False)


def _service(tmp_path, model, **options):
    return TranslationService(Inference(), lambda _: model, checkpoint_dir=tmp_path / 'cp', protector=None,
                              **options)


def _story(tmp_path, text='Sato smiled.\nThe sky is blue.\nSato left.\n'):
    path = tmp_path / 'story.txt'
    path.write_text(text, encoding='utf-8')
    return path


# ── Ollama 서버 설정 ──
def test_the_ollama_we_launch_uses_flash_attention_and_an_8bit_cache(tmp_path):
    from launcher.services.ollama import OllamaService
    service = OllamaService(tmp_path, model_dir=tmp_path / 'models')
    env = service.env_vars({})
    assert env['OLLAMA_FLASH_ATTENTION'] == '1' and env['OLLAMA_KV_CACHE_TYPE'] == 'q8_0'
    mine = service.env_vars({'OLLAMA_FLASH_ATTENTION': '0', 'OLLAMA_KV_CACHE_TYPE': 'f16'})
    assert mine['OLLAMA_FLASH_ATTENTION'] == '0' and mine['OLLAMA_KV_CACHE_TYPE'] == 'f16'   # 사용자 값 우선


# ── 문맥 창 ──
def test_the_context_window_grows_in_4k_steps_not_by_doubling():
    ctx, _predict = _budget(9000, 2600)          # 약 9.3K 토큰 필요
    assert ctx == 12288                          # 예전: 16384(두 배씩)
    assert _budget(100, 10)[0] == 4096
    assert _budget(10**6, 10**5)[0] == 16384 and _budget(10**6, 10**5, True)[0] == 32768


def test_the_job_window_follows_the_document_instead_of_a_fixed_12k():
    from core.tools.translation import Piece
    short = [Piece(i, 'はい、行きます。', '\n') for i in range(200)]       # 자막·대사: 짧은 줄
    long = [Piece(i, '長い段落。' * 120, '\n') for i in range(20)]         # 긴 문단
    small, big = _job_context(short, audit_think=False), _job_context(long, audit_think=False)
    assert small == 8192 and big > small
    assert _job_context(long, think=True) > big                           # 정밀 모드는 추론 몫까지
    assert _job_context(short) >= small                                   # 검수 추론 재번역도 들어간다


# ── 검수에 걸린 줄만 추론 ──
def test_only_lines_rejected_by_the_final_audit_are_retranslated_with_thinking(tmp_path):
    model = Model(stubborn={'The sky is blue.'})
    result = _service(tmp_path, model).translate_file(_story(tmp_path), model='m:1', target='한국어',
                                                     kind='general', keep_failed=True)
    assert result.text == '사또 웃었다.\n하늘이 파랗다.\n사또 떠났다.\n'
    translate = [(kwargs.get('think'), [row['text'] for row in data['items']])
                 for kind, kwargs, data in model.calls if kind == 'translate']
    thinking = [texts for think, texts in translate if think]
    assert thinking and all(texts == ['The sky is blue.'] for texts in thinking)   # 문제 줄만
    assert not translate[0][0]                                                     # 본 번역은 추론 없이
    assert result.audit_fixed >= 1


def test_audit_thinking_can_be_turned_off(tmp_path):
    model = Model(stubborn={'The sky is blue.'})
    _service(tmp_path, model, audit_think=False).translate_file(_story(tmp_path), model='m:1', target='한국어',
                                                                kind='general', keep_failed=True)
    assert not any(kwargs.get('think') for kind, kwargs, _data in model.calls if kind == 'translate')


# ── 번역 전 용어 검토 ──
def test_planned_terms_are_reviewed_before_translating_so_no_line_is_retranslated(tmp_path):
    model = Model(plan_term='사또', suggestion='사토')
    result = _service(tmp_path, model).translate_file(_story(tmp_path), model='m:1', target='한국어',
                                                     kind='general', pre_review=True)
    assert result.text == '사토 웃었다.\n하늘이 파랗다.\n사토 떠났다.\n'      # 처음부터 고친 표기로
    assert [(a.source, a.current, a.suggestion) for a in result.pre_review] == [('Sato', '사또', '사토')]
    assert result.revision['reviewed'] == frozenset({'Sato'})
    kinds = [kind for kind, _kwargs, _data in model.calls]
    assert kinds.index('review') < kinds.index('translate')
    _kind, kwargs, data = next(call for call in model.calls if call[0] == 'review')
    assert kwargs['think'] is False  # automatic review starts without reasoning
    assert data['review'][0]['examples'] == [{'source': 'Sato smiled.'}, {'source': 'Sato left.'}]


def test_without_the_option_terms_are_not_reviewed_before_translating(tmp_path):
    model = Model()
    result = _service(tmp_path, model).translate_file(_story(tmp_path), model='m:1', target='한국어',
                                                     kind='general')
    assert 'review' not in [kind for kind, _kwargs, _data in model.calls] and result.pre_review == ()
    assert '사또' in result.text


def test_a_folder_reviews_its_shared_terms_once_for_every_file(tmp_path):
    folder = tmp_path / 'book'
    folder.mkdir()
    (folder / '1.txt').write_text('Sato smiled.\n', encoding='utf-8')
    (folder / '2.txt').write_text('Sato left.\n', encoding='utf-8')
    model = Model()
    result = _service(tmp_path, model).translate_folder(folder, model='m:1', target='한국어', kind='general',
                                                       pre_review=True)
    assert sum(1 for kind, _k, _d in model.calls if kind == 'review') == 1
    assert [(a.source, a.suggestion) for a in result.pre_review] == [('Sato', '사토')]
    texts = sorted(item.text for _rel, item in result.translated)
    assert texts == ['사토 떠났다.\n', '사토 웃었다.\n']
    assert all(item.revision['reviewed'] == frozenset({'Sato'}) for _rel, item in result.translated)


# ── 실측 도구 ──
def test_the_benchmark_reports_time_calls_and_quality_per_file(tmp_path):
    from tools import benchmark_translation as bench
    data = tmp_path / 'data'
    data.mkdir()
    _story(data)
    (data / 'items.json').write_text(json.dumps({'name': 'Sato smiled.'}), encoding='utf-8')
    (data / 'README_사용안내.md').write_text('skip me', encoding='utf-8')
    files = bench.dataset_files(data)
    assert [path.name for path in files] == ['items.json', 'story.txt']
    reports = bench.run(_service(tmp_path, Model()), files, model='m:1', out=tmp_path / 'out', root=data,
                        echo=lambda _line: None)
    assert all(not r.error and r.calls >= 1 and r.units >= 1 and r.structure_ok for r in reports)
    assert (tmp_path / 'out' / 'story.txt').read_text(encoding='utf-8').startswith('사또')
    total = bench.summary(reports)
    assert total['files'] == 2 and total['failed'] == 0 and total['leftover_ratio'] == 0.0
    slower = dict(total, seconds=total['seconds'] + 10, calls=total['calls'] * 2)
    rows = bench.compare({'summary': slower}, {'summary': total})
    assert rows[1].startswith('seconds') and '-' in rows[2]
    assert bench.leftover_ratio('사토 雪梟駅', '한국어') > 0 and bench.leftover_ratio('雪梟駅', '日本語') == 0.0


def test_a_glossary_review_is_split_to_fit_the_window_the_job_already_uses():
    """검토 요청이 문맥 창을 키우면 모델을 다시 올리고, 커진 창이 이후 번역에도 쓰여 KV 캐시가 커진다."""
    from services.tools.translation import _review_glossary
    sizes = []

    class Client:
        def chat(self, model, messages, **kwargs):
            sizes.append((len(json.loads(messages[-1]['content'])['review']), kwargs['num_ctx']))
            return '{"reviews":[]}'
    terms = {'用語%02d' % i: '용어%d' % i for i in range(25)}
    examples = lambda source, _value: [{'source': (source + '。') * 60}]
    _review_glossary(Client(), 'm:1', terms, examples, 'Japanese', '한국어', '', limit=12288)
    assert sum(count for count, _ctx in sizes) == 25 and len(sizes) > 1
    assert all(ctx <= 12288 for _count, ctx in sizes)
    sizes.clear()
    _review_glossary(Client(), 'm:1', terms, examples, 'Japanese', '한국어', '')     # 제한 없으면 한 번에
    assert [count for count, _ctx in sizes] == [25]


class StubbornModel(Model):
    """추론 없이는 어떤 줄도 번역하지 못하는 모델(모든 줄이 검증에 실패해 원문 유지가 된다)."""
    def chat(self, name, messages, **kwargs):
        data = json.loads(messages[-1]['content'])
        if 'items' not in data:
            return super().chat(name, messages, **kwargs)
        self.calls.append(('translate', kwargs, data))
        out = [{'id': row['id'], 'text': ('번역된 문장 %s.' % row['text'].split()[-1].rstrip('.'))
                if kwargs.get('think') else row['text']} for row in data['items']]
        return json.dumps({'translations': out, 'new_terms': {}}, ensure_ascii=False)


def test_thinking_in_the_final_audit_is_bounded_and_never_retried(tmp_path):
    """분량이 큰 문서에서 100% 뒤에 오래 멈추던 원인: 문제 줄마다 추론 요청이 재시도·분할로 여러 번 나갔다."""
    from services.tools.translation import AUDIT_BATCH_ITEMS, AUDIT_THINK_LIMIT
    lines = ''.join('Line number %d.\n' % n for n in range(100))
    model = StubbornModel()
    phases = []
    result = _service(tmp_path, model).translate_file(
        _story(tmp_path, lines), model='m:1', target='한국어', kind='general', keep_failed=True,
        phase=lambda key, done, total: phases.append((key, done, total)))
    thinking = [data for kind, kwargs, data in model.calls if kind == 'translate' and kwargs.get('think')]
    assert len(thinking) == AUDIT_THINK_LIMIT // AUDIT_BATCH_ITEMS              # 한 묶음에 한 번씩만
    assert result.text.count('번역된 문장') == AUDIT_THINK_LIMIT                # 그 줄들은 고쳐졌다
    assert len(result.kept_lines) == 100 - AUDIT_THINK_LIMIT                    # 나머지는 예전처럼 원문 유지
    assert ('audit_think', 0, AUDIT_THINK_LIMIT // AUDIT_BATCH_ITEMS) in phases  # 화면에 단계를 알린다


def test_rechecking_retranslated_lines_does_not_rescan_the_whole_document(tmp_path, monkeypatch):
    calls = []
    real = translation._inconsistent_units
    monkeypatch.setattr(translation, '_inconsistent_units',
                        lambda *args: calls.append(args[4] if len(args) > 4 else None) or real(*args))
    lines = ''.join('Line number %d.\n' % n for n in range(60))
    _service(tmp_path, StubbornModel()).translate_file(_story(tmp_path, lines), model='m:1', target='한국어',
                                                       kind='general', keep_failed=True)
    assert sum(1 for only in calls if only is None) <= 3                       # 전체 검사는 몇 번뿐
    assert any(only for only in calls)                                         # 다시 번역한 줄만 확인


def test_the_audit_of_some_lines_matches_the_full_audit():
    from core.tools.translation import Piece
    from services.tools.translation_memory import TranslationMemory
    units = [Piece(i, text, '\n') for i, text in enumerate(['佐藤が来た。', '雨だ。', '佐藤が笑った。'])]
    complete = {0: '사토가 왔다.', 1: '雨だ。', 2: '사또가 웃었다.'}
    memory = TranslationMemory(terms={'佐藤': '사토'})
    memory.enforced, memory.target, memory.source_language = {}, 'Korean', 'Japanese'
    automatic = translation._audit(units, complete, memory, set())
    assert set(automatic) == {1}  # 자동 용어의 표기 차이는 강제 재번역하지 않는다
    assert translation._audit(units, complete, memory, set(), only=[2]) == {}

    memory.enforced = {'佐藤': '사토'}
    full = translation._audit(units, complete, memory, set())
    assert set(full) == {1, 2}  # 확정된 표기만 기존처럼 강제한다
    assert translation._audit(units, complete, memory, set(), only=[2]) == {2: full[2]}


def test_the_automatic_review_looks_at_the_most_frequent_terms_first(tmp_path):
    model = Model()
    service = _service(tmp_path, model)
    result = service.translate_file(_story(tmp_path, 'Sato smiled.\nSato left.\nTom came.\nSato sat.\n'),
                                    model='m:1', target='한국어', kind='general')
    service.review_terms([result], {'Tom': '톰', 'Sato': '사또'}, limit=1)
    _kind, _kwargs, data = [call for call in model.calls if call[0] == 'review'][-1]
    assert [item['source'] for item in data['review']] == ['Sato']


def test_a_review_batch_that_runs_out_of_output_keeps_the_others(tmp_path):
    from services.tools.translation import _review_glossary
    answers = iter([ValueError('Model output hit the length limit'),
                    '{"reviews":[{"source":"B","suggestion":"비","reason":"r"}]}'])

    class Client:
        def chat(self, model, messages, **kwargs):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
    terms = {'A%02d' % i: 'a' for i in range(25)}
    terms['B'] = 'b'
    advice = _review_glossary(Client(), 'm:1', terms, lambda *_: [], 'English', '한국어', '')
    assert [(a.source, a.suggestion) for a in advice] == [('B', '비')]


# ── 오래 걸리는 작업: 모델 서버가 한 번 멈춰도 작업 전체가 끝나지 않는다 ──
def _client(answers):
    """answers: 요청마다 돌려줄 것(스트림 줄 목록 또는 HTTPError)."""
    import io
    import urllib.error
    from integrations.ollama.client import OllamaClient

    class Response(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): self.close()

    class Opener:
        def open(self, request, timeout):
            answer = answers.pop(0)
            if isinstance(answer, int):
                raise urllib.error.HTTPError('u', answer, 'x', {}, io.BytesIO(
                    json.dumps({'error': 'llama runner process has terminated'}).encode()))
            return Response(b''.join(json.dumps(x).encode() + b'\n' for x in answer))
    return OllamaClient(opener=Opener(), timeout=5)


def test_a_crashed_runner_is_reported_as_a_server_error_but_a_refused_request_is_not():
    import pytest
    from integrations.ollama.client import ModelServerError
    with pytest.raises(ModelServerError, match='runner'):
        _client([500]).chat('m:1', [])
    with pytest.raises(ModelServerError, match='out of memory'):          # 답하는 도중 죽음
        _client([[{'message': {'content': '{"tr'}}, {'error': 'CUDA error: out of memory'}]]).chat('m:1', [])
    with pytest.raises(RuntimeError) as refused:                          # 4xx: 다시 물어도 같다
        _client([404]).chat('m:1', [])
    assert not isinstance(refused.value, ModelServerError)


def test_a_server_error_in_the_middle_of_a_long_job_is_retried_instead_of_ending_it(tmp_path, monkeypatch):
    from integrations.ollama.client import ModelServerError
    monkeypatch.setattr(translation, 'SERVER_RETRY_DELAY', 0)

    class Crashy(Model):
        def __init__(self, crash_at):
            super().__init__()
            self.n, self.crash_at = 0, set(crash_at)

        def chat(self, name, messages, **kwargs):
            self.n += 1
            if self.n in self.crash_at:
                raise ModelServerError('llama runner process has terminated: exit status 2')
            return super().chat(name, messages, **kwargs)

    path = _story(tmp_path, ''.join('Sato %d smiled.\nSato %d left.\n' % (i, i) for i in range(60)))
    model = Crashy(crash_at=(1, 3, 4))            # 계획 단계, 번역 중 연달아 두 번
    result = _service(tmp_path, model).translate_file(path, model='m:1', resume=False)
    assert result.count == 120 and 'Sato' not in result.output.read_text(encoding='utf-8')
    assert model.n > 3                           # 계획·번역 모두 실패한 요청을 다시 물었다


def test_a_server_that_keeps_failing_stops_with_its_own_words_and_keeps_the_progress(tmp_path, monkeypatch):
    import pytest
    from integrations.ollama.client import ModelServerError
    monkeypatch.setattr(translation, 'SERVER_RETRY_DELAY', 0)

    class Dies(Model):
        def __init__(self):
            super().__init__()
            self.translations = 0

        def chat(self, name, messages, **kwargs):
            if 'items' in json.loads(messages[-1]['content']):
                self.translations += 1
                if self.translations > 1:
                    raise ModelServerError('model requires more system memory')
            return super().chat(name, messages, **kwargs)

    text = ''.join('Sato %d smiled.\nSato %d left.\n' % (i, i) for i in range(30))
    path = _story(tmp_path, text)
    model = Dies()
    with pytest.raises(ModelServerError, match='system memory') as failed:
        _service(tmp_path, model).translate_file(path, model='m:1', partial=True)
    assert model.translations == 2 + translation.SERVER_RETRIES       # 몇 번만 다시 묻고 멈춘다
    assert failed.value.partial.read_text(encoding='utf-8').startswith('사또 0 웃었다.')   # 실패해도 남긴다
    resumed = _service(tmp_path, Model()).translate_file(path, model='m:1')
    assert resumed.resumed_units == 20                                  # 첫 배치는 그대로 이어 쓴다


def test_cancelling_while_waiting_to_retry_stops_at_once(tmp_path, monkeypatch):
    import time
    import pytest
    from integrations.ollama.client import ModelServerError
    monkeypatch.setattr(translation, 'SERVER_RETRY_DELAY', 30)
    stop = {'now': False}

    class Down:
        def chat(self, name, messages, **kwargs):
            raise ModelServerError('server busy')

    import threading
    client = translation._CountedClient(Down(), cancelled=lambda: stop['now'])
    threading.Timer(.3, lambda: stop.update(now=True)).start()    # 기다리는 동안 [중지]
    started = time.monotonic()
    with pytest.raises(InterruptedError):
        client.chat('m:1', [])
    assert time.monotonic() - started < 2


# ── 중지해도 그때까지 번역한 만큼 파일로 남긴다 ──
class _StopAfter(Model):
    """번역 요청 n번을 마친 뒤 사용자가 [중지]를 누른다."""
    def __init__(self, n):
        super().__init__()
        self.n, self.done = n, 0

    def chat(self, name, messages, **kwargs):
        answer = super().chat(name, messages, **kwargs)
        if 'items' in json.loads(messages[-1]['content']):
            self.done += 1
        return answer

    def stopped(self):
        return self.done >= self.n


def test_stopping_leaves_a_partial_file_and_resuming_finishes_and_removes_it(tmp_path):
    import pytest
    from services.tools.translation import partial_output
    lines = ['Sato %d smiled.' % i for i in range(50)]
    path = _story(tmp_path, '\n'.join(lines) + '\n')
    model = _StopAfter(1)
    with pytest.raises(InterruptedError) as stop:
        _service(tmp_path, model).translate_file(path, model='m:1', partial=True, cancelled=model.stopped)
    part = stop.value.partial
    assert part == partial_output(tmp_path / 'story.ko.txt') and part.name == 'story.ko (부분 번역).txt'
    done = part.read_text(encoding='utf-8').splitlines()
    assert done[:20] == ['사또 %d 웃었다.' % i for i in range(20)]     # 첫 배치(20줄)는 번역
    assert done[20:] == lines[20:]                                      # 나머지는 원문 그대로
    assert not (tmp_path / 'story.ko.txt').exists()                     # 완성본으로 착각하지 않게 다른 이름

    result = _service(tmp_path, Model()).translate_file(path, model='m:1', partial=True)
    assert result.resumed_units == 20 and not part.exists()            # 이어서 끝내면 부분 번역은 지운다
    assert result.output.read_text(encoding='utf-8').splitlines() == ['사또 %d 웃었다.' % i for i in range(50)]


def test_a_partial_json_keeps_its_structure(tmp_path):
    import pytest
    path = tmp_path / 'lines.json'
    path.write_text(json.dumps({'k%d' % i: 'Sato %d smiled.' % i for i in range(30)}), encoding='utf-8')
    model = _StopAfter(1)
    with pytest.raises(InterruptedError) as stop:
        _service(tmp_path, model).translate_file(path, model='m:1', partial=True, cancelled=model.stopped)
    data = json.loads(stop.value.partial.read_text(encoding='utf-8'))
    assert data['k0'] == '사또 0 웃었다.' and data['k29'] == 'Sato 29 smiled.'


def test_without_the_option_or_before_any_line_is_done_no_partial_file_is_made(tmp_path):
    import pytest
    path = _story(tmp_path, ''.join('Sato %d smiled.\n' % i for i in range(30)))
    model = _StopAfter(1)
    with pytest.raises(InterruptedError) as stop:                # 기본값(자막 도구 등): 남기지 않음
        _service(tmp_path, model).translate_file(path, model='m:1', cancelled=model.stopped)
    assert not hasattr(stop.value, 'partial')
    with pytest.raises(InterruptedError) as early:               # 계획 단계에서 중지: 남길 번역이 없다
        _service(tmp_path, Model()).translate_file(path, model='m:1', partial=True, resume=False,
                                                    cancelled=lambda: True)
    assert not hasattr(early.value, 'partial')
    assert not list(tmp_path.glob('*부분 번역*'))


def test_a_folder_scan_does_not_take_a_partial_file_for_a_source(tmp_path):
    from services.tools.translation import scan_folder
    (tmp_path / 'a.txt').write_text('x', encoding='utf-8')
    (tmp_path / 'a.ko (부분 번역).txt').write_text('x', encoding='utf-8')
    files, _others = scan_folder(tmp_path)
    assert [path.name for path in files] == ['a.txt']


# ── 반복 루프·끝없는 추론: 출력 한도에 닿은 요청을 같은 모양으로 되풀이하지 않는다 ──
class _Runaway(Model):
    """poison 줄을 번역하려 하면 출력 한도까지 되풀이한다(think_only면 추론할 때만)."""
    def __init__(self, poison, think_only=False):
        super().__init__()
        self.poison, self.think_only, self.loops, self.think_loops = poison, think_only, 0, 0

    def chat(self, name, messages, **kwargs):
        from integrations.ollama.client import OutputLimitError
        body = messages[-1]['content']
        if body.startswith('TRANSLATE_SINGLE:'):
            texts = [body.split('\n', 1)[1]]
        else:
            data = json.loads(body)
            texts = [row['text'] for row in data.get('items', ())]
        if self.poison in texts and (kwargs.get('think') or not self.think_only):
            self.loops += 1
            self.think_loops += bool(kwargs.get('think'))
            raise OutputLimitError('Model output hit the length limit')
        if body.startswith('TRANSLATE_SINGLE:'):
            return json.dumps({'translation': texts[0].replace('Sato', '사또').replace('smiled.', '웃었다.')},
                              ensure_ascii=False)
        return super().chat(name, messages, **kwargs)


def _numbered(tmp_path, count=40):
    return _story(tmp_path, ''.join('Sato %d smiled.\n' % i for i in range(count)))


def test_the_client_reports_a_length_cut_answer_as_an_output_limit():
    import pytest
    from integrations.ollama.client import OutputLimitError
    with pytest.raises(OutputLimitError):
        _client([[{'message': {'content': 'ha ha'}, 'done': True, 'done_reason': 'length'}]]).chat('m:1', [])
    assert issubclass(OutputLimitError, ValueError)         # 예전처럼 ValueError로 받는 곳도 그대로


def test_endless_reasoning_on_one_line_is_retried_once_without_reasoning(tmp_path):
    model = _Runaway('Sato 7 smiled.', think_only=True)
    result = _service(tmp_path, model).translate_file(_numbered(tmp_path), model='m:1', precise=True,
                                                      keep_failed=True)
    assert model.loops == 1 and not result.kept_lines                  # 예전: 11번 한도까지 생성하고 원문 유지
    assert '사또 7 웃었다.' in result.output.read_text(encoding='utf-8')


def test_a_line_that_always_loops_is_narrowed_down_without_repeating_the_same_request(tmp_path):
    model = _Runaway('Sato 7 smiled.')
    result = _service(tmp_path, model).translate_file(_numbered(tmp_path), model='m:1', precise=True,
                                                      keep_failed=True)
    assert result.kept_lines == (8,)                                    # 그 줄만 원문 유지, 나머지는 번역
    assert model.loops <= 8                                             # 예전: 11번(정밀 모드 7만여 토큰)
    assert model.think_loops <= 2       # 추론으로는 번역 때·검수 때 한 번씩만(그 뒤는 추론 없이)


# ── 끝나지 않는 추론: 한도에 닿은 답을 버리고 같은 추론을 되풀이하지 않는다 ──
class _Overthinker(Model):
    """추론을 켜면 언제나 출력 한도까지 고민하다 끝나는 모델(실측: abliterix 12B가 용어 1개에 2,500토큰 넘게)."""
    def chat(self, name, messages, **kwargs):
        from integrations.ollama.client import OutputLimitError
        if kwargs.get('think'):
            self.calls.append(('overthink', kwargs, {}))
            raise OutputLimitError('Model output hit the length limit')
        return super().chat(name, messages, **kwargs)


def test_a_model_whose_reasoning_never_ends_stops_getting_reasoning_requests(tmp_path):
    model = _Overthinker(stubborn={'The sky is blue.'})
    service = _service(tmp_path, model)
    result = service.translate_file(_story(tmp_path), model='m:1', target='한국어', kind='general',
                                    keep_failed=True, pre_review=True)
    overthinks = [kwargs for kind, kwargs, _data in model.calls if kind == 'overthink']
    assert len(overthinks) == 1  # only the difficult sentence needed reasoning
    service.review_terms([result], {'Sato': '사또'})  # explicit deep review reaches second strike
    service.review_terms([result], {'Sato': '사또'})
    assert len([1 for kind, *_ in model.calls if kind == 'overthink']) == translation.OVERTHINK_STRIKES


def test_a_reasoning_request_that_finishes_resets_the_count():
    from integrations.ollama.client import OutputLimitError
    answers = iter(['limit', 'ok', 'limit', 'ok'])

    class Client:
        def __init__(self):
            self.thinks = []

        def chat(self, model, messages, **kwargs):
            self.thinks.append(kwargs.get('think'))
            if next(answers) == 'limit':
                raise OutputLimitError('Model output hit the length limit')
            return '{}'

    inner, shared = Client(), {}
    client = translation._CountedClient(inner, overthink=shared)
    for _ in range(4):
        try:
            client.chat('m:1', [], think=True)
        except OutputLimitError:
            pass
    assert inner.thinks == [True] * 4 and shared == {'m:1': 0} and client.think_skipped == 0


def test_a_term_review_cut_off_while_reasoning_is_asked_again_without_reasoning(tmp_path):
    model = _Overthinker()
    advice = translation._review_glossary(translation._CountedClient(model), 'm:1', {'Sato': '사또'},
                                          lambda source, value: [], 'English', '한국어', 'story')
    assert [item.suggestion for item in advice] == ['사토']          # 예전: 묶음을 버려 제안 없음
    asked = [(kind, kwargs.get('think')) for kind, kwargs, _data in model.calls]
    assert asked == [('overthink', True), ('review', False)]


def test_the_review_reasoning_budget_follows_the_number_of_terms():
    one, full = translation._review_think_tokens(1), translation._review_think_tokens(translation.REVIEW_BATCH)
    assert one < 2048 and full == translation.REVIEW_THINK_TOKENS


def test_planning_answers_are_held_to_their_keys_by_a_schema(tmp_path):
    model = Model()
    _service(tmp_path, model).translate_file(_story(tmp_path), model='m:1', target='한국어', kind='general')
    plan = [kwargs for kind, kwargs, _data in model.calls if kind == 'plan']
    assert plan and plan[0]['format']['required'] == ['summary', 'style', 'terms', 'speakers', 'notes', 'other_senses']
