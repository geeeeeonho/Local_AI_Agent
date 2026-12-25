"""Synthetic SRT replay. Only the batch schedule and elapsed ticks come from the log."""
import io
import json

from integrations.ollama.client import OllamaClient
from services.tools import translation as tr
from services.tools.translation_memory import Checkpoint, TranslationMemory
from test_translation_speed import _service


def expected(i):
    return f'사토가 전하는 제{i}회 소식입니다.' + (' 역' if i==76 else '')


class Replay:
    def __init__(self, difficult=None, omit_once=False):
        self.omit_once = omit_once
        self.difficult = difficult
        self.reasoned = []
        self.flags = []
        self.durations = iter([52, 56, 56, 54, 10, 56, 56, 56, 24, 8, 6])
        self.imputed_seconds = 0

    def open(self, request, timeout):
        payload = json.loads(request.data)
        flag = payload.get('think')
        self.flags.append(flag)
        if flag and self.difficult is None:
            return io.BytesIO(b'{"error":"model does not support thinking"}\n')
        chunks = []
        if flag is None:
            seconds = next(self.durations, 0)
            self.imputed_seconds += seconds
            chunks.append({'message': {'thinking':'x' * (seconds * 170)}})
        raw = payload['messages'][-1]['content']
        if raw.startswith('TRANSLATE_SINGLE:'):
            answer = {'translation':expected(76).replace('역','駅')}
        else:
            data = json.loads(raw)
            if 'lines' in data:
                answer = {'fixes':[{'id':0,'fragment':'駅','translation':'역'}]}
            else:
                answer = {'translations':[
                    {'id':r['id'], 'text':expected(r['id']).replace('역','駅')}
                    for r in data['items']]}
                if flag:
                    self.reasoned.append(([r['id'] for r in data['items']],payload['options']['num_predict']))
                elif self.difficult:
                    for r in answer['translations']:
                        if r['id'] in self.difficult:
                            r['text']=r['text'].replace('사토','사또')
                # Original replay targets a separate seven-row verification batch.
                # Also inject the same omission regardless of batch layout.
                if self.omit_once and any(row['id']==29 for row in data['items']):
                    self.omit_once=False
                    answer['translations']=[r for r in answer['translations'] if r['id']!=29]
                elif len(data['items'])==7 and data['items'][0]['id']==23:
                    answer['translations'].pop()
        chunks.append({'message':{'content':json.dumps(answer)},'done':True})
        return io.BytesIO(b''.join(json.dumps(x).encode()+b'\n' for x in chunks))


def replay(tmp_path, monkeypatch, difficult=None, *, omit_once=False):
    path = tmp_path/'news.srt'
    def cue(i):
        end = '、' if i < 22 and i%3 != 2 else '。'
        if i==76:
            end+=' 駅'
        return (f'{i+1}\n00:{i//60:02}:{i%60:02},000 --> 00:{i//60:02}:{i%60:02},900\n'
                f'佐藤がお伝えする第{i}回のニュースです{end}\n\n')
    path.write_text(''.join(map(cue,range(172))),encoding='utf8')
    # A resumed file: early cues used a different spelling before the name was learned.
    saved = {i:expected(i).replace('사토','사또') if i<23 else
             expected(i)+(' SF' if i<30 else '') for i in range(76)}
    monkeypatch.setattr(Checkpoint,'completed',lambda self:dict(saved))
    monkeypatch.setattr(Checkpoint,'memory',lambda self:TranslationMemory(terms={'佐藤':'사토'}))
    # 이 재현은 이전 회차에서 실제로 사용된 표기를 이어받은 상황이다.
    monkeypatch.setattr(tr.TranslationService, '_inherited',
                        staticmethod(lambda _point: (frozenset({'佐藤'}), [], ())))
    boundaries = (76,84,103,123,141,160,172)
    monkeypatch.setattr(tr,'_adaptive_groups',lambda *_:
                        [range(a,b) for a,b in zip(boundaries,boundaries[1:])])
    server = Replay(difficult,omit_once)
    phases = []
    result = _service(tmp_path,OllamaClient(opener=server)).translate_file(
        path,model='m:1',kind='subtitle',source_language='日本語',keep_failed=True,
        phase=lambda *args:phases.append(args))
    return result, server, phases


def test_subtitle_replay(tmp_path,monkeypatch):
    result, server, phases = replay(tmp_path,monkeypatch)
    assert result.resumed_units==76 and result.count==172
    assert result.metrics['translate']['deferred']==1
    assert result.metrics['recovery'].get('http_requests',0)==0
    assert result.metrics['recovery']['queued_for_audit']==1
    assert result.metrics['verify']['fixed']==7
    assert result.metrics['verify'].get('http_requests',0)==0
    assert ('verify',0,7) in phases and ('repair',0,1) in phases
    assert result.metrics['audit']['term']==23 and result.audit_fixed==31
    assert not result.kept_lines and not result.review_lines
    assert result.text.count('-->')==172
    assert result.revision['complete']=={i:expected(i) for i in range(172)}
    assert all(flag is False for flag in server.flags)
    assert len(server.flags)==9


def test_option_fallback_keeps_disable_explicit_and_is_per_model(monkeypatch):
    client = OllamaClient()
    seen = []

    def stream(payload, *_):
        flag = payload.get('think')
        seen.append(flag)
        if flag or (payload['model']=='old' and flag is False):
            raise RuntimeError('unsupported think option')
        return 'ok'

    monkeypatch.setattr(client,'_chat_stream',stream)
    for model,flag in [('m',True),('m',False),('m',True),('old',True),('old',False)]:
        assert client.chat(model,[],think=flag)=='ok'
    assert seen==[True,False,False,False,True,False,None,None]
    assert client.can_think('other') and not client.can_think('m')


def test_reasoning_guard_applies_only_before_answer_and_during_finish(monkeypatch):
    from services.tools import translation_metrics as costs
    clock = [0.]
    monkeypatch.setattr(costs,'monotonic',lambda:clock[0])
    for stage,requested,limit in [('audit_think',True,16),('repair',False,8),('verify',False,8),
                                  ('audit',False,8),('translate',True,16)]:
        stats = costs.RequestStats(costs.TranslationMetrics(),stage,[])
        stats.begin_http()
        stats['think_enabled']=requested
        assert not stats.observe('thinking',1024)
        clock[0]+=limit
        assert stats.observe('thinking',1024)==(stage!='translate')
        stats['answer_chars']=100
        assert not stats.observe('content',1024)


def test_ignored_false_stops_before_repeated_verify_calls(monkeypatch):
    import pytest
    raw = json.dumps({'message':{'thinking':'x'*1700}}).encode()+b'\n'
    client=OllamaClient()
    monkeypatch.setattr(client,'_open',lambda *_:io.BytesIO(raw))
    counted=tr._CountedClient(client)
    counted.metrics.stage='verify'
    with pytest.raises(tr.OutputLimitError):
        counted.chat('m',[],think=False)
    row=counted.metrics.stages['verify']
    assert row['unexpected_reasoning']==row['reasoning_stops']==1


def test_nonproductive_audits_cool_down_then_probe_again(tmp_path):
    from test_translation_speed import Model, _story

    class Unchanged(Model):
        def chat(self,name,messages,**kwargs):
            data=json.loads(messages[-1]['content'])
            if 'items' not in data:
                return super().chat(name,messages,**kwargs)
            self.calls.append(('translate',kwargs,data))
            return json.dumps({'translations':data['items']})

    model=Unchanged()
    result=_service(tmp_path,model).translate_file(
        _story(tmp_path,''.join(f'Line number {i}.\n' for i in range(24))),
        model='m:1',kind='general',keep_failed=True)
    row=result.metrics['audit_think']
    assert row['fixed']==0 and row['cooldown_skips']==3 and row['calls']==3
    assert len(result.kept_lines)==24


def test_linked_cue_lengths_are_measured_per_sentence():
    from core.tools.translation import Piece
    units=[]
    outputs={}
    for i in range(0,24,3):
        units.extend([Piece(i,'あ'*10,'',joins=1),Piece(i+1,'い'*10,'',joined=1,joins=1),
                      Piece(i+2,'う'*10,'',joined=1)])
        outputs.update({i:'가'*2,i+1:'나'*2,i+2:'다'*26})
    assert tr._length_median(units,outputs,set())==1


def test_audit_activity_explains_causes_and_outcome():
    from apps.shared.job_stages import translation_activity
    assert '용어 23줄' in translation_activity('audit_summary',24,0,{'term':23,'language':1})
    result=translation_activity('audit_result',23,0,dict(review=0,kept=1,codes=7,
                                                           reasoning=3,unexpected=1,stopped=1))
    assert '원문 유지 1줄' in result and '미요청 1회' in result


def test_only_remaining_name_needs_reasoning(tmp_path,monkeypatch):
    result,server,_=replay(tmp_path,monkeypatch,{22})
    assert server.reasoned==[([22],512+tr.AUDIT_SHORT_TOKENS)]
    assert result.metrics['audit']['fixed']==29
    assert result.metrics['audit_think']['fixed']==1
    assert result.audit_fixed==31 and not result.kept_lines and not result.review_lines
    assert result.revision['complete']=={i:expected(i) for i in range(172)}


def test_all_short_name_corrections_can_still_escalate(tmp_path,monkeypatch):
    result,server,_=replay(tmp_path,monkeypatch,set(range(23)))
    assert len(server.reasoned)==4 and len(server.flags)==13
    assert result.metrics['audit_think']['fixed']==23
    assert result.revision['complete']=={i:expected(i) for i in range(172)}


def test_a_name_can_move_but_not_cover_two_mentions():
    from core.tools.translation import Piece
    memory=TranslationMemory(terms={'佐藤':'사토'})
    memory.enforced={'佐藤':'사토'}
    memory.source_language, memory.target, memory.allow_sentence_moves='Japanese','Korean',True
    units=[Piece(0,'佐藤は、','',joins=1),Piece(1,'行った。','',joined=1)]
    answer={0:'그때',1:'사토가 갔다.'}
    assert not tr._audit(units,answer,memory,set())
    units[1]=Piece(1,'佐藤と行った。','',joined=1)
    assert set(tr._audit(units,answer,memory,set()))=={0}


def test_missing_correction_is_retried_alone_even_if_thinking_is_refused(tmp_path,monkeypatch):
    result,server,_=replay(tmp_path,monkeypatch,omit_once=True)
    assert server.flags==[False]*9+[True,False]
    assert result.metrics['audit_think']['fixed']==1
    assert result.metrics['verify']['fixed']==7
    assert result.revision['complete']=={i:expected(i) for i in range(172)}
    assert not result.review_lines and not result.kept_lines
