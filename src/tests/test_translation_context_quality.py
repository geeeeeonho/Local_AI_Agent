"""문맥 번역 품질 규칙: 대사 글 감지, 용어로 굳히면 안 되는 말, 주의점 전달, 줄 번호 키 응답, 잘린 응답 살리기."""
import json
import time
from pathlib import Path

import pytest

from core.tools.translation import prepare
from integrations.ollama.client import OutputLimitError
from services.tools import translation as tr
from services.tools.translation_memory import (MAX_NOTES, TranslationMemory, _source_order, _unlooped, initial_memory, name_counts, name_readings, names_also_words,
                                               repeated_entities, sample_document, term_candidate)
from tools import evaluate_translation as evaluate

STORY = '''The Door

"You look awful," Mira said.
"Fine." Crow shrugged.

A crow landed on the sill, but Crow didn't look up.
"Going alone?"
"Fine."
'''


class Model:
    """계획·번역 요청을 기록하고, 줄 번호를 키로 답하는 가짜 모델."""
    def __init__(self, plan=None, answers=None, cut_after=None):
        self.plan = plan or {}
        self.answers = answers or {}
        self.cut_after = cut_after
        self.plans, self.batches, self.formats = [], [], []

    def chat(self, model, messages, *, format=None, **_options):
        system, user = messages[0]['content'], messages[-1]['content']
        if system.startswith('You prepare a compact'):
            self.plans.append(json.loads(user))
            return json.dumps({'summary': 's', 'style': 'plain', 'terms': [], 'speakers': [], 'notes': [], **self.plan},
                              ensure_ascii=False)
        if 'TRANSLATE_SINGLE' in user:
            return json.dumps({'translation': '한 줄 번역.'}, ensure_ascii=False)
        data = json.loads(user)
        if 'items' not in data:
            return json.dumps({'summary': '줄거리', 'reviews': [{'source': row['source'], 'status': 'keep'}
                                                              for row in data.get('review', ())]}, ensure_ascii=False)
        self.batches.append((system, data))
        self.formats.append(format)
        lines = {str(row['id']): self.answers.get(row['id'], '번역 %s.' % '가나다라마바사아자차카타파하'[row['id'] % 14])
                 for row in data['items']}
        answer = json.dumps({'translations': lines}, ensure_ascii=False)
        if self.cut_after is not None:
            cut = answer.index('"%d":' % self.cut_after)
            self.cut_after = None
            error = OutputLimitError('cut')
            error.partial = answer[:cut] + '"%d": "끝나지 않은' % self.cut_after if self.cut_after else answer[:cut + 9]
            raise error
        return answer


class Inference:
    def ensure_ready(self):
        return 'http://127.0.0.1:1'

    def local_models(self):
        return ['m:1']


def service(tmp_path, model):
    return tr.TranslationService(Inference(), lambda _endpoint: model, checkpoint_dir=tmp_path / 'state', protector=None)


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding='utf-8')
    return path


# ── 문서 유형 ──
def test_prose_with_spoken_lines_is_a_story():
    assert prepare(STORY, '.txt').selected == 'novel'
    assert prepare('夜\n「行くぞ」\n「はいはい」\n「先に行って」\n終わり', '.txt').selected == 'novel'
    assert prepare('“Go.”\nHe left.\n“Fine.”\n“Wait!” she said.', '.md').selected == 'novel'


@pytest.mark.parametrize('text', [
    'Install the app.\nOpen the "Settings" page.\nChoose "Network".\nPress Save.\n',
    '"apple"\n"banana"\n"cherry"\n"grape"\n',
    'The report has three parts.\nIt covers sales.\nIt covers costs.\n',
])
def test_quoted_words_do_not_make_a_document_a_story(text):
    assert prepare(text, '.txt').selected == 'general'


def test_code_lines_in_a_detected_story_stay_untouched():
    doc = prepare(STORY + '\nconst gateId = "NX-07";\n', '.txt')
    assert doc.selected == 'novel' and all('gateId' not in segment.text for segment in doc.segments)


# ── 용어 후보 ──
def test_a_name_spelled_like_a_word_is_a_term_but_a_reply_is_not():
    assert term_candidate('Crow', '크로우', STORY)            # 문장 가운데서도 대문자
    assert not term_candidate('Fine', '좋아', STORY)          # 늘 한마디 대답
    assert not term_candidate('You', '너', 'You said it. Did you?')
    text = '「はいはい」律は答えた。\n「白紙」は隠語だ。白紙をつかんだ。'
    assert not term_candidate('はいはい', '네네', text)
    assert term_candidate('白紙', '백지', text)


def test_readings_and_structured_speakers_become_name_candidates():
    doc = prepare('小鳥遊（たかなし）澪（みお）が来た。', '.txt')
    assert name_readings(doc.source) == {'小鳥遊': 'たかなし', '澪': 'みお'}
    assert {'小鳥遊', '澪'} <= set(repeated_entities(doc))
    game = json.dumps([{'code': 101, 'parameters': ['', 0, 0, 2, '沈岚']}, {'code': 401, 'parameters': ['行。']},
                       {'code': 0, 'parameters': []}], ensure_ascii=False)
    assert '沈岚' in repeated_entities(prepare(game, '.json'))


def test_a_short_document_is_planned_from_its_full_text():
    long_line = 'A' * 900 + ' the ending matters.'
    assert 'the ending matters.' in sample_document(prepare(long_line + '\nNext.', '.txt'))


# ── 계획 ──
def test_planning_reads_rows_notes_and_other_senses():
    doc = prepare(STORY, '.txt')
    model = Model({'terms': [{'source': 'Crow', 'target': '크로우'},
                             {'source': 'Mira', 'target': '미라'}, {'source': 'Nobody', 'target': '없음'}],
                   'speakers': [{'name': 'Mira', 'voice': 'casual'}], 'notes': ['Crow is a man.'] * 3 + ['x'] * 9,
                   'other_senses': [{'source': 'Crow', 'meaning': 'the bird', 'target': '까마귀'},
                                    {'source': 'Crow', 'meaning': 'a tool', 'target': '쇠지레'},
                                    {'source': 'Mira', 'meaning': 'a star', 'target': '미라'}]})
    memory = initial_memory(model, 'm:1', doc, '한국어', 'natural')
    assert memory.terms == {'Crow': '크로우', 'Mira': '미라'} and memory.speakers == {'Mira': 'casual'}
    assert memory.senses == {'Crow': 'the bird: 까마귀; a tool: 쇠지레'} and memory.whole
    assert memory.notes == ['Crow is a man.', 'x'] and len(memory.notes) <= MAX_NOTES
    again = TranslationMemory.from_json(memory.to_json())
    assert (again.notes, again.senses, again.whole) == (memory.notes, memory.senses, True)


def test_a_looping_summary_is_cut_where_it_starts_repeating():
    assert _unlooped('문을 닫는다. ' + '공조를 위해 ' * 20) == '문을 닫는다.'
    assert _unlooped('하하하 웃으며 문을 닫았다.') == '하하하 웃으며 문을 닫았다.'


def test_a_term_with_another_sense_is_advice_not_a_rule(tmp_path):
    plan = {'terms': [{'source': 'Crow', 'target': '크로우'},
                      {'source': 'Mira', 'target': '미라'}], 'notes': ['Crow is a man.'],
            'other_senses': [{'source': 'Crow', 'meaning': 'the bird', 'target': '까마귀'}]}
    model = Model(plan, {1: '“꼴이 엉망이네.” 미라가 말했다.'})
    result = service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', STORY), model='m:1', pre_review=True)
    assert result.revision['memory'].enforced == {'Mira': '미라'}
    data = json.loads(model.batches[0][1]['document_memory'])
    assert data['translation_notes'] == ['Crow is a man.'] and data['terminology_other_senses'] == {'Crow': 'the bird: 까마귀'}


def test_latin_terms_match_whole_words_only():
    memory = TranslationMemory(terms={'Ren': '렌'})
    memory.enforced = {'Ren': '렌'}
    assert tr._validate('Wren left.', '콜은 떠났다.', memory, {}) == '콜은 떠났다.'
    with pytest.raises(ValueError):
        tr._validate('Ren left.', '그는 떠났다.', memory, {})


# ── 본문 요청 ──
def test_lines_are_answered_by_number_and_missing_new_terms_are_not_asked_twice(tmp_path):
    model = Model()
    result = service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', STORY), model='m:1')
    lines = model.formats[0]['properties']['translations']
    assert lines['required'] == [str(row['id']) for row in model.batches[0][1]['items']]
    assert 'new_terms' not in model.formats[0]['properties']      # 계획이 글 전체를 읽었다
    assert result.kept_lines == () and '번역 가.' in result.text


def test_finished_lines_of_a_cut_answer_are_kept(tmp_path):
    model = Model(cut_after=5)
    result = service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', STORY), model='m:1')
    asked = [[row['id'] for row in data['items']] for _system, data in model.batches]
    assert asked[0] == list(range(result.count)) and min(asked[1]) >= 5
    assert result.kept_lines == ()


def test_finished_lines_ignore_the_cut_line_and_new_terms():
    text = '{"translations": {"0": "가 \\"나\\"", "1": "다", "2": "라'
    assert tr._finished_lines(text) == {0: '가 "나"', 1: '다'}
    assert tr._finished_lines('{"translations": {"3": "가"}, "new_terms": {"9": "나"}}') == {3: '가'}
    assert tr._finished_lines('사과') == {}


def test_the_lines_after_a_batch_are_shown_as_context(tmp_path):
    text = '\n'.join('"Line %d is spoken here."' % n for n in range(tr.MAX_BATCH_ITEMS)) + '\nHe did not mean it.\nEnd.'
    text += ''.join('\nThen came %s.' % chr(97 + n) for n in range(tr.TAIL_ITEMS))
    model = Model()
    service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', text), model='m:1')
    assert model.batches[0][1]['next_source_lines'] == ['He did not mean it.', 'End.']


def test_a_planned_name_keeps_the_order_of_the_source():
    terms = {'Wren Cole': '콜 렌', 'Mira Vale': '미라 베일', 'Dr. Voss': '보스 박사'}
    assert _source_order(terms) == {'Wren Cole': '렌 콜', 'Mira Vale': '미라 베일', 'Dr. Voss': '보스 박사'}


def test_a_short_tail_joins_the_batch_before_it(tmp_path):
    text = '\n'.join('"The %s one is spoken here."' % chr(97 + n) for n in range(tr.MAX_BATCH_ITEMS + tr.TAIL_ITEMS))
    model = Model()
    service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', text), model='m:1')
    assert [len(data['items']) for _, data in model.batches] == [tr.MAX_BATCH_ITEMS + tr.TAIL_ITEMS]


# ── 게임 데이터 ──
def _game():
    rows = []
    for name, line in (('沈岚', '行。'), ('米拉', '走吧。'), ('沈岚', '行。'), ('米拉', '真的？')):
        rows += [{'code': 101, 'parameters': ['', 0, 0, 2, name]}, {'code': 401, 'parameters': [line]}]
    return json.dumps({'list': rows + [{'code': 0, 'parameters': []}]}, ensure_ascii=False)


def test_name_boxes_are_translated_once_and_dialogue_keeps_its_voice(tmp_path):
    model = Model(answers={0: '선란', 2: '미라'})
    result = service(tmp_path, model).translate_file(write(tmp_path, 'Map001.json', _game()), model='m:1')
    system, data = model.batches[0]
    texts = [row['text'] for row in data['items']]
    assert texts.count('沈岚') == 1 and texts.count('米拉') == 1 and texts.count('行。') == 2
    assert tr.GAME_DIALOGUE in system
    names = [row['parameters'][4] for row in json.loads(result.text)['list'] if row['code'] == 101]
    assert names == ['선란', '미라', '선란', '미라']


# ── 채점 도구 ──
@pytest.mark.skipif(not evaluate.DATASET.is_dir(), reason='시험 문서는 저장소에 넣지 않는다')
def test_the_benchmark_rubric_points_at_real_source_lines():
    expected = json.loads((evaluate.DATASET / 'expected.json').read_text(encoding='utf-8'))
    for name, checks in expected['files'].items():
        rows = evaluate.score_file(evaluate.DATASET / name, evaluate.DATASET / name, checks)
        assert len(rows) == len(checks)
    assert evaluate.jobs() == ['single/translation_benchmark_en.txt', 'single/translation_benchmark_ja.md',
                               'single/translation_benchmark_zh_game.json', 'pairs/en', 'pairs/ja']


def test_scoring_reports_missing_and_forbidden_expressions(tmp_path):
    source = write(tmp_path, 'a.txt', 'A crow landed.\n\nCrow left.\n')
    good, bad = write(tmp_path, 'b.txt', '까마귀가 앉았다.\n\n크로우가 떠났다.\n'), write(tmp_path, 'c.txt', '까마귀.\n\n까마귀가 떠났다.\n')
    checks = [{'at': 'Crow left', 'kind': 'name', 'what': '별명', 'all': ['크로우'], 'none': '까마귀'}]
    assert evaluate.summary({'a': evaluate.score_file(source, good, checks)})['passed'] == 1
    assert evaluate.score_file(source, bad, checks)[0]['missing'] == ['크로우', '있으면 안 됨: 까마귀']
    assert not evaluate.score_file(source, write(tmp_path, 'd.txt', '한 줄'), checks)[0]['passed']


# ── 이름의 일부 · 보호 값 ──
def test_part_of_a_planned_name_gets_its_own_form_in_either_order():
    text = 'Ren Asagiri met Wren Cole. Then Asagiri left and Cole stayed.\nJune Vale came in June, June said.'
    plan = {'terms': [{'source': 'Ren Asagiri', 'target': '아사기리 렌'}, {'source': 'Wren Cole', 'target': '렌 콜'},
                      {'source': 'June Vale', 'target': '준 베일'}]}
    memory = initial_memory(Model(plan), 'm:1', prepare(text, '.txt'), '한국어', 'natural')
    assert (memory.terms['Asagiri'], memory.terms['Cole'], memory.terms['June']) == ('아사기리', '콜', '준')
    memory.enforced = tr._bindable(memory, set(memory.terms))
    assert 'Asagiri' in memory.enforced and 'June' not in memory.enforced       # 6월일 수도 있다


def test_variables_are_shown_to_the_model_and_restored(tmp_path):
    source = '{player} has {gold} G left at NX-07.'
    model = Model(answers={0: '{player}의 잔액은 {gold} G이고 위치는 NX-07이다.'})
    result = service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', source), model='m:1')
    assert model.batches[0][1]['items'][0]['text'] == source
    assert result.text == '{player}의 잔액은 {gold} G이고 위치는 NX-07이다.' and len(model.batches) == 1


def test_a_damaged_variable_is_asked_again_with_placeholders(tmp_path):
    class Forgetful(Model):
        def chat(self, model, messages, **options):
            data = messages[-1]['content']
            if '"items"' in data and '__LOCALAI_KEEP_' in data.split('"items"')[1]:
                token = tr._TOKEN.search(data.split('"items"')[1]).group()
                self.answers = {0: token + '님, 안녕하세요.'}
            return super().chat(model, messages, **options)
    model = Forgetful(answers={0: '플레이어님, 안녕하세요.'})
    result = service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', 'Hello there, {player}.'), model='m:1',
                                                     keep_failed=True)
    assert result.text == '{player}님, 안녕하세요.' and len(model.batches) == 2


def test_codes_that_also_appear_as_plain_text_stay_hidden():
    tokens = {'__LOCALAI_KEEP_5de7b630_0000__': '007', '__LOCALAI_KEEP_5de7b630_0001__': '\\V[1]'}
    text = '007 and __LOCALAI_KEEP_5de7b630_0000__ __LOCALAI_KEEP_5de7b630_0001__'
    assert tr._reveal(text, tokens) == (text, [])


def test_a_full_name_written_with_readings_gives_both_parts():
    text = '小鳥遊（たかなし）澪（みお）は記録係だ。\n澪は先生ではない。'
    plan = {'terms': [{'source': '小鳥遊澪', 'target': '타카나시 미오'}], 'speakers': [{'name': '小鳥遊澪', 'voice': 'polite'}]}
    memory = initial_memory(Model(plan), 'm:1', prepare(text, '.txt'), '한국어', 'natural')
    assert (memory.terms['小鳥遊'], memory.terms['澪']) == ('타카나시', '미오') and memory.speakers['澪'] == 'polite'
    assert '澪' not in tr._bindable(memory, set(memory.terms))          # 한 글자는 다른 낱말의 일부일 수 있다


# ── 용어 검토 ──
class Reviewer:
    def __init__(self, **changes):
        self.changes, self.asked = changes, []

    def chat(self, _model, messages, **_options):
        rows = json.loads(messages[-1]['content'])['review']
        self.asked.append(rows)
        return json.dumps({'reviews': [{'source': row['source'], 'status': 'change', 'suggestion': self.changes[row['source']],
                                        'reason': '표기'} if row['source'] in self.changes else
                                       {'source': row['source'], 'status': 'keep'} for row in rows]}, ensure_ascii=False)


NAMES = {'小鳥遊澪': '타카나시 미오', '小鳥遊': '타카나시', '澪': '미오', '玻璃堂': '하리도'}


def _reviewed(reviewer, terms=NAMES):
    line = [{'source': '小鳥遊（たかなし）澪（みお）は玻璃堂の記録係だった。'}]
    statuses = {}
    advice = tr._review_glossary(reviewer, 'm:1', terms, lambda source, _value: [] if len(source) == 4 else line,
                                 'Japanese', '한국어', '', automatic=True, statuses=statuses)
    return {item.source: item.suggestion for item in advice}, statuses


def test_a_review_asks_once_per_name_and_sends_each_line_once():
    reviewer = Reviewer()
    advice, statuses = _reviewed(reviewer)
    assert [row['source'] for row in reviewer.asked[0]] == ['小鳥遊澪', '玻璃堂'] and len(reviewer.asked) == 1
    assert [len(row['examples']) for row in reviewer.asked[0]] == [1, 0]
    assert not advice and set(statuses.values()) == {'keep'} and set(statuses) == set(NAMES)


def test_a_changed_name_changes_its_parts():
    advice, statuses = _reviewed(Reviewer(小鳥遊澪='다카나시 미오'))
    assert advice == {'小鳥遊澪': '다카나시 미오', '小鳥遊': '다카나시'} and statuses['澪'] == 'keep'


def test_parts_that_no_longer_match_are_reviewed_on_their_own():
    reviewer = Reviewer(小鳥遊澪='다카나시미오')
    _advice, statuses = _reviewed(reviewer)
    assert [row['source'] for row in reviewer.asked[1]] == ['小鳥遊', '澪'] and statuses['小鳥遊'] == 'keep'


# ── 대본 ──
STAGE_JA = '第一幕\n\n健太「早く来いよ」\n女将「ただいま参ります」\n灯りが消える。\n健太「なんだよ」\n'


def test_a_script_shows_who_speaks_to_the_plan_and_the_lines(tmp_path):
    for name, text, speakers in (('a.txt', STAGE_JA, [''] * 5),
                                 ('b.txt', 'DESSA: Sit down.\nTOBY: Um, sorry?\nDESSA: Now.\n', ['DESSA', 'TOBY', 'DESSA'])):
        model = Model()
        service(tmp_path, model).translate_file(write(tmp_path, name, text), model='m:1')
        assert [row['speaker'] for row in model.batches[0][1]['items']] == speakers
        assert ('健太「早く来いよ」' if name == 'a.txt' else 'TOBY: Um, sorry?') in model.plans[0]['distributed_samples']


def test_narration_that_ends_in_a_quote_is_not_a_script():
    from core.tools.translation import cast
    assert cast(STAGE_JA) == {'健太', '女将'}
    assert not cast('彼は「はい」\n彼は「いいえ」\n彼女も「はい」\n彼は「そう」')
    assert not cast('題名「春」\n作者「山」\n出版「川」')


def test_a_voice_is_scored_over_every_line_of_a_person(tmp_path):
    assert [evaluate.speech_level(text) for text in ('앉으세요.', '앉아. 지금 당장이라고 했다.', '빨리 가자! 어서요.', '음…')] == \
        ['polite', 'casual', 'mixed', '']
    source = write(tmp_path, 'a.txt', STAGE_JA)
    done = write(tmp_path, 'b.txt', '제1막\n\n켄타 「빨리 오라고 했잖아」\n여주인 「지금 갑니다」\n불이 꺼진다.\n켄타 「무슨 일이에요」\n')
    rows = evaluate.score_voices(source, done, {'健太': 'casual', '女将': 'polite'})
    assert [row['passed'] for row in rows] == [False, True] and '무슨 일이에요' in rows[0]['text']


def test_a_script_line_keeps_the_notation_of_the_source():
    source = '健太（小声）「早く来いよ」'
    assert tr._clean_answer(source, '켄타(작게): "빨리 와"') == '켄타(작게)「빨리 와」'
    assert tr._clean_answer(source, '켄타(작게)「빨리 와」') == '켄타(작게)「빨리 와」'
    assert tr._clean_answer('He said: hi', '그가 말했다: "안녕"') == '그가 말했다: "안녕"'


def test_later_batches_hear_how_each_person_spoke(tmp_path):
    text = ''.join('%s: Line about the %s door.\n' % ('GRANT' if n % 2 else 'TOBY', chr(97 + n)) for n in range(26))
    text = 'DESSA: Listen to me, all of you.\n' + text + 'NOVA: Goodbye then, everyone.\n'
    model = Model(answers={n: '%s번 문이라고 했잖아.' % '가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허'[n] for n in range(28)})
    service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', text), model='m:1')
    (_, first), (system, second) = model.batches[:2]
    assert 'voice_samples' not in first and set(second['voice_samples']) == {'GRANT', 'TOBY'}
    assert second['voice_samples']['GRANT'].endswith('했잖아.') and 'voice_samples shows' in system


def test_straight_quotes_are_shown_as_pairs_and_given_back(tmp_path):
    source = '"Fine." June said it through her teeth.'
    model = Model(answers={0: '“알았어.” 준이 이를 악물고 말했다.'})
    result = service(tmp_path, model).translate_file(write(tmp_path, 'a.txt', source), model='m:1')
    assert model.batches[0][1]['items'][0]['text'] == '“Fine.” June said it through her teeth.'
    assert result.text == '"알았어." 준이 이를 악물고 말했다.'
    assert tr._curl('12" pipe') == '12" pipe' and tr._curl('“a” "b"') == '“a” "b"'


def test_a_leftover_inside_a_word_is_not_patched():
    assert tr._needs_whole_line('메시지가 단말기에亮했다.', [('script', '亮', 'han')])
    assert tr._needs_whole_line('화면이 亮했다.', [('script', '亮', 'han')])
    assert tr._needs_whole_line('그는 "話を盛らないで" 말했다.', [('script', '話を盛らないで', 'han')])
    assert not tr._needs_whole_line('그는 佐藤와 갔다.', [('script', '佐藤', 'han')])


def test_names_that_are_also_words_are_shown_to_the_plan():
    text = 'They called Rook at once. A rook struck the window.\nThen Mira met Rook.'
    assert names_also_words(text, ['Rook', 'Mira']) == {'Rook': ['They called Rook at once. A rook struck the window.']}
    model = Model()
    initial_memory(model, 'm:1', prepare(text, '.txt'), '한국어', 'natural')
    assert 'Rook' in model.plans[0]['names_also_words']
    model = Model({'terms': [{'source': 'Rook', 'target': '룩'}]})
    assert '"rook" in lower case' in initial_memory(model, 'm:1', prepare(text, '.txt'), '한국어', 'natural').senses['Rook']


def test_a_quoted_code_phrase_is_a_term_wherever_it_is_said():
    text = 'Walker had a code phrase: "the kettle is cold" meant danger. "you are late" she said.\n"glow up," she said.'
    assert term_candidate('the kettle is cold', '주전자가 차갑다', text)
    assert not term_candidate('glow up', '멋져지다', text) and not term_candidate('meant danger', '위험', text)
    assert tr._mentions('the kettle is cold', 'He said: "The kettle is cold."')
    memory = TranslationMemory(terms={'the kettle is cold': '주전자가 차갑다'})
    assert '주전자가 차갑다' in memory.prompt('"The kettle is cold."')


def test_a_voice_is_kept_under_the_label_the_script_uses():
    doc = prepare('DESSA: Sit down.\nTOBY: Um, sorry?\nDESSA: Now, Toby.\n', '.txt')
    plan = Model({'speakers': [{'name': 'Dessa', 'voice': 'commanding, casual'}, {'name': 'Toby', 'voice': 'timid'}]})
    assert initial_memory(plan, 'm:1', doc, '한국어', 'natural').speakers == {'DESSA': 'commanding, casual', 'TOBY': 'timid'}


def test_quotes_follow_the_source():
    fix = tr._source_quotes
    assert fix('「はいはい」', '「알았다고."') == '「알았다고.」'
    assert fix('ミラは笑った。「草」', '미라는 웃었다. "ㅋㅋ"') == '미라는 웃었다. 「ㅋㅋ」'
    assert fix('"Fine." She left.', '“알았어.” 그녀는 떠났다.') == '"알았어." 그녀는 떠났다.'
    assert fix('「A」と「B」', '"A"와 B') == '"A"와 B' and fix('no quotes', '"인용"') == '"인용"'
    assert fix('「A」 “B”', '"A" "B"') == '"A" "B"'


def test_markdown_marks_are_mentioned_only_where_they_are_used(tmp_path):
    model = Model(answers={0: '그녀는 **결코** 아니라고 했다.'})
    service(tmp_path, model).translate_file(write(tmp_path, 'a.md', 'She said **never** again.'), model='m:1')
    model.answers = {}
    service(tmp_path, model).translate_file(write(tmp_path, 'b.md', 'She never said it.'), model='m:1')
    systems = [system for system, _data in model.batches]
    assert 'markdown marks' in systems[0] and 'markdown marks' not in systems[-1]


@pytest.mark.parametrize('source, answer, expected', [
    ('白い紙とは区別していた。', '하얀 종이와는 구분했다.",', '하얀 종이와는 구분했다.'),
    ('彼は「行く」と言った。', '그는 "간다"고 했다.",', '그는 「간다」고 했다.'),
    ('He said, "Go."', '그가 말했다. "가.",', '그가 말했다. "가."'),
    ('"Wait",', '"잠깐",', '"잠깐",'),
])
def test_json_marks_left_at_the_end_of_a_line_are_dropped(source, answer, expected):
    assert tr._clean_answer(source, answer) == expected


@pytest.mark.parametrize('source, answer, expected', [
    ('"Hello," he said.', '「こんにちは」と彼は言った。', '「こんにちは」と彼は言った。'),
    ('「行く」と言った。', '"I am going," he said.', '"I am going," he said.'),
    ('「行く」と言った。', '「I am going," he said.', '「I am going,」 he said.'),
    ('「行く」と言った。', '"간다"고 했다.', '「간다」고 했다.'),
])
def test_quotation_marks_native_to_the_target_language_are_kept(source, answer, expected):
    assert tr._clean_answer(source, answer) == expected


def test_a_glossary_term_also_covers_its_plural():
    assert tr._mentions('Potion', 'Three Potions left')
    assert not tr._mentions('Ren', 'Wren opened the door')


def test_finding_names_in_a_long_novel_stays_fast():
    names = [a + b + c for a in 'BCDFGHJKLM' for b in ('ar', 'el', 'in', 'or', 'un') for c in ('ba', 'de', 'ki', 'lo', 'mu')]
    text = ''.join(f'"We should go," {names[i % 250]} said. She saw {names[(i * 7) % 250]} near the old house, and she waved.\n'
                   for i in range(8000))
    started = time.perf_counter()
    found = dict(name_counts(prepare(text, '.txt')))
    assert time.perf_counter() - started < 5
    assert names[0] in found and 'She' not in found


def test_a_replaced_word_leaves_no_spaces_in_japanese():
    assert tr._splice('こんばんは、お darling たち。', 'darling', '愛しい人') == 'こんばんは、お愛しい人たち。'
    assert tr._splice('그 darling 은', 'darling', '자기') == '그 자기 은'


def test_a_script_line_takes_the_notation_of_an_english_script():
    source, answer = '女将「ようこそ」', 'Okami: "Welcome."'
    assert tr._clean_answer(source, answer) == answer
    assert not tr._misbehaviour(source, answer)
    assert not tr._misbehaviour('第三幕　旅館「月見荘」・夜', 'Act 3: Tsukimisou Inn - Night')
    assert tr._misbehaviour('雨が降っていた。', 'Kenta: It was raining.')
    assert tr._misbehaviour('船は出た。', 'UNIT-9: The ship has left.')


def test_a_fixed_term_may_change_case_inside_a_sentence():
    assert tr._term_present('刑事', 'Detective', 'Why is a detective here?', None)
    assert not tr._term_present('刑事', 'Detective', 'Why is he here?', None)
