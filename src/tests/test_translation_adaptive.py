"""Translation cost and quality invariants independent of a local model."""
import json

import pytest

from core.tools.translation import Piece
from integrations.ollama.client import ModelServerError, OutputLimitError
from services.tools import translation as tr
from services.tools.languages import check_output, ReviewError
from services.tools.translation_memory import TranslationMemory, Checkpoint
from test_translation_speed import _client, _service, _story, Model


def test_only_uncertain_terms_with_evidence_escalate():
    calls = []
    statuses = {}

    class Reviewer:
        def chat(self, model, messages, **options):
            keys = [r['source'] for r in json.loads(messages[-1]['content'])['review']]
            calls.append((keys, options['think'], options['format'] is tr.RECHECK_SCHEMA))
            if options['format'] is tr.RECHECK_SCHEMA:
                return '{"reviews":[{"source":"May","status":"change","suggestion":"메이","reason":"인명"}]}'
            return '{"reviews":[{"source":"Bob","status":"keep"},{"source":"May","status":"uncertain"}]}'

    terms = {'May':'5월','Bob':'밥','Missing':'누락'}
    advice = tr._review_glossary(Reviewer(),'m',terms,lambda *_:[{'source':'May saw Bob.'}],
                                 'English','한국어','',automatic=True,statuses=statuses)
    assert statuses == {'May':'change','Bob':'keep','Missing':'failed'}
    assert [a.source for a in advice] == ['May']
    assert calls == [(list(terms),False,False), (['May'],False,True)]      # 자동 검토는 추론하지 않는다


@pytest.mark.parametrize('response', ['{}','not JSON','{"reviews":[]}',
    '{"reviews":[{"source":"Sato","status":"keep"},{"source":"Sato","status":"change"}]}'])
def test_missing_invalid_or_conflicting_verdict_is_not_reused(response,tmp_path):
    class Reviewer(Model):
        def chat(self, name, messages, **kwargs):
            if 'review' in json.loads(messages[-1]['content']):
                return response
            return super().chat(name,messages,**kwargs)
    service = _service(tmp_path,Reviewer())
    result = service.translate_file(_story(tmp_path),model='m:1',pre_review=True)
    assert not result.revision['reviewed']
    assert service.last_review_status['Sato']=='failed'


def test_automatic_review_skips_enforced_terms_at_both_ends(tmp_path):
    model = Model()
    service = _service(tmp_path,model)
    result = service.translate_file(_story(tmp_path),model='m:1',glossary={'Sato':'고정'},pre_review=True)
    assert service.review_terms([result],result.glossary,automatic=True)==()
    assert service.last_review_status['Sato']=='skipped'
    assert not any(stage=='review' for stage,*_ in model.calls)


def test_partial_rows_are_saved_before_transport_failure(tmp_path):
    class Partial(Model):
        def chat(self,name,messages,**kwargs):
            rows=json.loads(messages[-1]['content']).get('items')
            if not rows:
                return super().chat(name,messages,**kwargs)
            if len(rows)==3:
                return '{"translations":[{"id":0,"text":"사또 웃었다."}]}'
            assert all(r['id']!=0 for r in rows)
            raise InterruptedError('stopped')
    path=_story(tmp_path)
    with pytest.raises(InterruptedError):
        _service(tmp_path,Partial()).translate_file(path,model='m:1')
    result=_service(tmp_path,Model()).translate_file(path,model='m:1')
    assert result.resumed_units==1


def test_server_and_format_retries_share_http_limit(monkeypatch):
    monkeypatch.setattr(tr,'SERVER_RETRY_DELAY',0)
    client=tr._CountedClient(_client([500,[{'message':{'content':'{}'},'done':True,'eval_count':5}]]))
    client.metrics.remaining=2
    assert tr._unit_chat(client,[1],'m',[])=='{}'
    with pytest.raises(tr.BudgetExceeded):
        tr._unit_chat(client,[1],'m',[])
    row=client.metrics.report()['plan']
    assert row['http_requests']==2 and row['eval_count']==5 and row['server_retries']==1


def test_incomplete_stream_and_reasoning_loop_are_distinct():
    with pytest.raises(ModelServerError,match='missing done'):
        _client([[{'message':{'content':'{}'}}]]).chat('m',[])
    repeated='I need to consider this sentence again. '*60
    client=tr._CountedClient(_client([[{'message':{'thinking':repeated}}]]))
    with pytest.raises(OutputLimitError,match='loop'):
        client.chat('m',[],think=True)
    assert client.metrics.report()['plan']['thinking_chars']==len(repeated)


def test_learned_term_requires_one_verified_pair():
    memory=TranslationMemory()
    items=[(0,Piece(0,'佐藤が来た','')),(1,Piece(1,'別の人',''))]
    tr._learn_terms(memory,{'佐藤':'사토'},items,['왔다','사토가 웃었다'])
    assert '佐藤' not in memory.terms


def test_number_move_needs_complete_sentence_and_preserved_value():
    memory=TranslationMemory()
    memory.source_language,memory.target,memory.allow_sentence_moves='English','Korean',True
    units=[Piece(0,'She bought 42','',joins=1),Piece(1,'red roses.','',joined=1)]
    complete={0:'그녀는 빨간 장미를',1:'42송이 샀다.'}
    assert not tr._audit(units,complete,memory,set())
    assert 0 in tr._audit(units,{**complete,1:'142송이 샀다.'},memory,set())
    assert 0 in tr._audit(units,{0:complete[0]},memory,set())
    with pytest.raises(ReviewError):
        check_output('Room 12','312호','English','Korean')


def test_atomic_batch_rolls_back_when_meta_write_fails(tmp_path):
    point=Checkpoint(tmp_path,'test')
    point.connection.execute("CREATE TRIGGER fail BEFORE INSERT ON meta BEGIN SELECT RAISE(ABORT,'stop'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        point.save_batch([(0,'text')], failures={0})
    assert point.completed()=={}
    point.close()


def test_malformed_batches_stop_splitting_and_report_every_failure(tmp_path):
    class Malformed:
        def chat(self,*args,**kwargs):
            return '{}'
    path=_story(tmp_path,''.join('Line number %d.\n'%i for i in range(20)))
    result=_service(tmp_path,Malformed(),audit_think=False).translate_file(path,model='m:1',keep_failed=True)
    assert result.kept_lines==tuple(range(1,21))
    assert result.metrics['translate']['calls']<=30


def test_repeated_split_shrinks_and_clean_batches_restore_capacity():
    from services.tools.translation_metrics import TranslationMetrics
    metrics=TranslationMetrics()
    units=[Piece(i,'Hello.','') for i in range(80)]
    groups=tr._adaptive_groups(units,metrics)
    assert len(next(groups))==20
    metrics.stages['translate']['splits']=2
    assert [len(g) for g in groups]==[10,10,10,10,20]


def test_matrix_varies_only_review_budgets():
    from tools.benchmark_translation import review_matrix
    calls=[]

    class Review:
        def chat(self,model,messages,**options):
            calls.append((options['think'],options['num_predict']))
            return '{"reviews":[{"source":"Monday","status":"keep"}]}'

    results=review_matrix(Review,'model')
    assert len(results)==6 and all(row['correct']==1 for row in results)
    assert calls[::5]==[(True,4608),(False,512),(True,1024),(True,1536),(True,2560),(False,512)]


def test_cancellation_is_not_a_transport_retry(tmp_path,monkeypatch):
    def unexpected_delay(*_):
        pytest.fail('cancelled request entered retry backoff')

    class Cancel(Model):
        def chat(self,name,messages,**kwargs):
            if 'items' in json.loads(messages[-1]['content']):
                raise InterruptedError('cancel')
            return super().chat(name,messages,**kwargs)
    monkeypatch.setattr(tr.time,'sleep',unexpected_delay)
    with pytest.raises(InterruptedError):
        _service(tmp_path,Cancel()).translate_file(_story(tmp_path),model='m:1')


def test_failed_escalation_remains_unreviewed():
    class Reviewer:
        def chat(self,model,messages,**kwargs):
            if kwargs['format'] is tr.RECHECK_SCHEMA:
                raise OutputLimitError('length')
            return '{"reviews":[{"source":"May","status":"uncertain"}]}'
    status={}
    assert not tr._review_glossary(Reviewer(),'m',{'May':'5월'},lambda *_:[{'source':'May arrived.'}],
                                   'English','한국어','',automatic=True,statuses=status)
    assert status=={'May':'failed'}


@pytest.mark.parametrize('source,answer', [
    ('The fee was 30000 won.', '요금은 3만 5천 원이었다.'),
    ('Room 42 and bus 42.', '42호와 버스.'),
    ('Room 007 and code 007.', '007호와 코드 7.'),
    ('Total 1000000000.', '합계는 1000000001이다.'),
    ('Reference 12345678901234567890.', '참조 번호 12345678901234567891.'),
    ('Value 0.00000001.', '값은 0.00000002이다.'),
    ('Weight 0.001 kg.', '무게는 1킬로그램이다.'),
])
def test_quantity_evidence_is_used_only_once(source, answer):
    with pytest.raises(ReviewError, match='Number changed'):
        check_output(source, answer, 'English', 'Korean')


def test_linked_cues_do_not_hide_dropped_repeat():
    memory = TranslationMemory()
    memory.source_language, memory.target, memory.allow_sentence_moves = 'English', 'Korean', True
    units = [Piece(0, 'Room 42 and', '', joins=1), Piece(1, 'bus 42.', '', joined=1)]
    assert tr._audit(units, {0:'42호와', 1:'버스.'}, memory, set())
    assert not tr._audit(units, {0:'42호와', 1:'42번 버스.'}, memory, set())


def test_rejected_stream_option_retries_once_without_disabling_on_crash():
    client = _client([[{'error':'model does not support thinking'}],
                      [{'message':{'content':'ok'},'done':True}]])
    assert client.chat('m', [], think=True) == 'ok'
    assert client._no_think
    client = _client([[{'message':{'thinking':'partial'}}, {'error':'runner failed during thinking'}]])
    with pytest.raises(ModelServerError):
        client.chat('m', [], think=True)
    assert not getattr(client, '_no_think', False)



def test_automatic_terms_are_suggestions_but_reviewed_terms_are_mandatory():
    memory = TranslationMemory(terms={'佐藤': '사토'})
    memory.source_language, memory.target = 'Japanese', 'Korean'

    # 모델이 문맥에 맞춰 다른 표기를 택해도 자동 용어만으로는 재번역하지 않는다.
    assert tr._validate('佐藤が来た。', '사또가 왔다。', memory, {}) == '사또가 왔다。'

    # 사용자가 검토·확정한 표기는 계속 강제한다.
    memory.enforced = {'佐藤': '사토'}
    with pytest.raises(ReviewError, match='Enforced glossary'):
        tr._validate('佐藤が来た。', '사또가 왔다。', memory, {})


def test_only_mixed_automatic_name_spellings_are_soft_reviewed():
    from core.tools.translation import Piece

    memory = TranslationMemory(terms={'佐藤': '사토'})
    memory.source_language, memory.target = 'Japanese', 'Korean'
    units = [Piece(0, '佐藤が来た。', '\n'), Piece(1, '佐藤が笑った。', '\n')]

    mixed = {0: '사토가 왔다.', 1: '사또가 웃었다.'}
    assert tr._soft_term_variants(units, mixed, memory, set()) == {1}

    consistent_alternative = {0: '사또가 왔다.', 1: '사또가 웃었다.'}
    assert tr._soft_term_variants(units, consistent_alternative, memory, set()) == set()


def test_auto_terms_are_not_used_for_unconditional_local_replacement():
    from services.tools.translation import _apply_known_terms

    memory = TranslationMemory(terms={'佐藤': '사토'})
    source, answer = '佐藤が来た。', '佐藤가 왔다.'
    assert _apply_known_terms(source, answer, memory) == answer

    memory.enforced = {'佐藤': '사토'}
    assert _apply_known_terms(source, answer, memory) == '사토가 왔다.'


def test_translation_prompt_separates_suggested_and_mandatory_terms():
    from core.tools.translation import Piece, prepare

    class Capture:
        def chat(self, model, messages, **options):
            self.system = messages[0]['content']
            self.data = json.loads(messages[-1]['content'])
            return json.dumps({'translations': [{'id': 0, 'text': '사토가 왔다.'}], 'new_terms': {}},
                              ensure_ascii=False)

    memory = TranslationMemory(terms={'佐藤': '사또', '高橋': '다카하시'})
    memory.enforced = {'高橋': '다카하시'}
    text = '佐藤が来た。高橋も来た。'
    doc = prepare(text + '\n', '.txt')
    client = Capture()
    tr._ask(client, 'm', [(0, Piece(0, text, '\n'))], memory, '한국어',
            'natural', 'general', [], doc, think=False)

    assert 'context-aware suggestions' in client.system
    assert client.data['mandatory_terminology'] == {'高橋': '다카하시'}
    assert client.data['document_memory']
