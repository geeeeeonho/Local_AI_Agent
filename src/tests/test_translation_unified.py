"""Behavioural limits on calls per row, including validation after correction."""
import json

from services.tools import translation as tr
from test_translation_speed import _service, _story


class Scripted:
    def __init__(self, *responses):
        self.responses=iter(responses)
        self.calls=[]

    def chat(self,model,messages,**options):
        raw=messages[-1]['content']
        assert not raw.startswith('TRANSLATE_SINGLE:')
        data=json.loads(raw)
        if 'distributed_samples' in data:
            return json.dumps({'summary':'story','terms':{'佐藤':'사토'},'speakers':{}})
        self.calls.append((options['think'],data))
        answer=next(self.responses)
        if isinstance(answer,str):
            return answer
        return json.dumps({'translations':[{'id':i,'text':v} for i,v in answer.items()]})


def run(tmp_path,model,text,**options):
    return _service(tmp_path,model).translate_file(
        _story(tmp_path,text),model='m:1',source_language='日本語',keep_failed=True,**options)


def test_number_term_script_and_identifier_share_one_prompt(tmp_path):
    bad='사또가 48개를 駅 SF에서 샀다.'
    good='사토가 42개를 역에서 샀다.'
    model=Scripted({0:bad,1:'날씨가 좋다.'},{0:good})
    result=run(tmp_path,model,'佐藤が駅で42個買った。\n晴れです。\n',glossary='佐藤 = 사토')
    assert result.text==good+'\n날씨가 좋다.\n'
    assert not result.kept_lines and not result.review_lines
    assert [flag for flag,_ in model.calls]==[False,False]
    row,=model.calls[-1][1]['items']
    assert row['previous_translation']==bad
    for hint in ('Number changed','inconsistent','駅','SF'):
        assert hint in row['previous_problem']
    assert result.audit_fixed==1


def test_glossary_name_is_repaired_without_a_second_call(tmp_path):
    model=Scripted({0:'佐藤가 왔다.'})
    result=run(tmp_path,model,'佐藤が来た。',glossary='佐藤 = 사토')
    assert result.text=='사토가 왔다.' and len(model.calls)==1
    assert result.metrics['audit']['local_fixed']==1


def test_repeated_echo_uses_third_attempt_for_reasoning(tmp_path):
    source='今日は学校に行きます。'
    model=Scripted({0:source},{0:source},{0:'오늘 학교에 갑니다.'})
    result=run(tmp_path,model,source)
    assert result.text=='오늘 학교에 갑니다.'
    assert [flag for flag,_ in model.calls]==[False,False,True]


def test_json_trailing_comma_is_repaired_without_touching_quoted_text(tmp_path):
    model=Scripted('{"translations":[{"id":0,"text":"안녕,]",},],}')
    result=run(tmp_path,model,'こんにちは]')
    assert result.text=='안녕,]' and len(model.calls)==1


def test_local_terms_never_cascade_or_rewrite_placeholders():
    memory=tr.TranslationMemory(terms={'佐藤':'사토','사토':'다른 이름','cat':'고양이','KEEP':'변경'})
    memory.enforced=dict(memory.terms)
    text='佐藤 사토 scatter cat __LOCALAI_KEEP_abcd1234_0000__'
    assert tr._apply_known_terms(text,text,memory)=='사토 다른 이름 scatter 고양이 __LOCALAI_KEEP_abcd1234_0000__'


def test_automatic_terms_are_not_forced_into_the_translation():
    memory=tr.TranslationMemory(terms={'佐藤':'사토','cat':'고양이','NX-07':'엔엑스-07'})
    assert tr._apply_known_terms('佐藤 cat NX-07','佐藤 cat NX-07',memory)=='佐藤 cat 엔엑스-07'
