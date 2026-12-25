"""번역 처리 효율: 같은 요청 되풀이 줄이기, 글자 없는 줄의 오검수, 줄바꿈 종류별 이어지는 줄."""
import json
import time

from core.tools.translation import Piece, continuations, prepare
from services.tools import translation
from services.tools.translation_memory import TranslationMemory


class _Doc:
    """_ask가 보는 문서 모양(화자·절 없음)."""
    source = ''
    segments = ()


def _memory():
    memory = TranslationMemory()
    memory.enforced, memory.target, memory.source_language = {}, 'Korean', 'English'
    return memory


class Stubborn:
    """'Stuck line.'은 어떻게 물어도 원문 그대로 돌려준다(검증 실패). 나머지는 번역한다."""
    def __init__(self):
        self.requests = []

    def chat(self, model, messages, **kwargs):
        user = messages[-1]['content']
        if user.startswith('TRANSLATE_SINGLE:'):
            self.requests.append(('single', 1))
            return json.dumps({'translation': user.split('\n', 1)[1]})
        data = json.loads(user)
        self.requests.append(('batch', len(data['items'])))
        out = [{'id': row['id'], 'text': row['text'] if row['text'] == 'Stuck line.' else '번역된 줄입니다.'}
               for row in data['items']]
        return json.dumps({'translations': out, 'new_terms': {}}, ensure_ascii=False)


def _segment(text):
    from core.tools.translation import Segment
    return Segment(0, len(text), text)


def test_a_line_already_asked_alone_is_not_asked_the_same_way_again():
    texts = ['First line.', 'Stuck line.', 'Third line.']
    doc = _Doc()
    doc.segments = tuple(_segment(text) for text in texts)
    units = [Piece(i, text, '\n') for i, text in enumerate(texts)]
    client, review = Stubborn(), set()
    translation._translate_batch(client, 'm', list(enumerate(units)), _memory(), '한국어', 'natural',
                                 'general', [], [{}, {}, {}], doc, failures=set(), review=review)
    # 전체 배치 → 그 줄만 배치 형식으로 한 번 → 단일 요청. 예전에는 같은 한 줄 요청을 세 번 더 보냈다.
    assert client.requests == [('batch', 3), ('batch', 1), ('single', 1)]
    assert review == {1}                          # 원문 단어가 남은 줄은 검토 목록에


def test_lines_without_letters_are_not_reported_as_untranslated():
    units = [Piece(0, '__LOCALAI_KEEP_0123abcd_0000__ 2047', '\n'), Piece(1, 'Open the door.', '\n')]
    complete = {0: '__LOCALAI_KEEP_0123abcd_0000__ 2047', 1: 'Open the door.'}
    issues = translation._audit(units, complete, _memory(), set())
    assert set(issues) == {1} and 'untranslated' in issues[1]


def test_carriage_return_files_still_find_the_heading_line():
    for newline in ('\n', '\r\n', '\r'):
        source = newline.join(['# Title,', 'next line', '', 'A line,', 'goes on.']) + newline
        doc = prepare(source, '.md')
        units = translation._units(doc)[0]
        joins = continuations(doc, units)
        texts = [unit.text for unit in units]
        assert texts.index('Title,') not in joins                  # 제목 줄은 다음 줄로 잇지 않는다
        assert joins.get(texts.index('A line,')) == texts.index('goes on.')


class Recording(Stubborn):
    """요청마다 seed를 기록한다."""
    def __init__(self):
        super().__init__()
        self.seeds = []

    def chat(self, model, messages, **kwargs):
        self.seeds.append(kwargs.get('seed'))
        return super().chat(model, messages, **kwargs)


def test_the_first_request_has_a_fixed_seed_and_retries_change_it():
    texts = ['First line.', 'Stuck line.']
    doc = _Doc()
    doc.segments = tuple(_segment(text) for text in texts)
    units = [Piece(i, text, '\n') for i, text in enumerate(texts)]
    client = Recording()
    translation._translate_batch(client, 'm', list(enumerate(units)), _memory(), '한국어', 'natural',
                                 'general', [], [{}, {}], doc, failures=set(), review=set())
    assert client.seeds[0] == translation.SEED                 # 같은 입력이면 같은 첫 답(재현 가능)
    assert client.seeds[1] != client.seeds[0]                  # 다시 물을 때는 다른 표본


def test_every_request_through_the_service_client_carries_a_seed():
    seen = []

    class Client:
        def chat(self, model, messages, **kwargs):
            seen.append(kwargs.get('seed'))
            return '{}'

    counted = translation._CountedClient(Client())
    counted.chat('m', [], temperature=.1)
    counted.chat('m', [], temperature=.1, seed=99)
    assert seen == [translation.SEED, 99]


class Echo:
    """번역 요청에 든 줄을 기록하고 '번역'한다."""
    def __init__(self):
        self.asked = []

    def chat(self, model, messages, **kwargs):
        data = json.loads(messages[-1]['content'])
        if 'items' not in data:
            return json.dumps({'summary': 'story', 'style': '', 'terms': {}, 'speakers': {}})
        self.asked += [row['text'] for row in data['items']]
        out = [{'id': row['id'], 'text': row['text'].replace('Open the door', '문을 열어라')}
               for row in data['items']]
        return json.dumps({'translations': out, 'new_terms': {}}, ensure_ascii=False)


class _Inference:
    def ensure_ready(self):
        return 'http://127.0.0.1:11434'

    def local_models(self):
        return ['m:1']


def test_lines_with_only_codes_and_numbers_are_not_sent_to_the_model(tmp_path):
    source = tmp_path / 'ui.txt'
    source.write_text('Open the door.\n\\V[12] / 300\n……！\nOpen the door, \\N[1].\n', encoding='utf-8')
    model = Echo()
    service = translation.TranslationService(_Inference(), lambda _: model, checkpoint_dir=tmp_path / 'cp',
                                             protector=None)
    result = service.translate_file(source, model='m:1', target='한국어', kind='general')
    assert result.text == '문을 열어라.\n\\V[12] / 300\n……！\n문을 열어라, \\N[1].\n'
    assert all(any(char.isalpha() for char in translation._TOKEN.sub(' ', text)) for text in model.asked)


def test_the_story_summary_sees_the_whole_stretch_since_the_last_update():
    units = [Piece(i, 'Story line %03d.' % i, '\n') for i in range(200)]
    complete = {i: '번역 %d' % i for i in range(200)}
    window = translation._story_window(units, complete, 199, 15 * 100)     # 마지막 100줄 분량
    assert len(window) == translation.ROLLING_PAIRS and window == sorted(window)
    assert window[0] == 100 and window[-1] == 199                             # 끝 몇 줄만이 아니라 고르게
    assert translation._story_window(units, complete, 9, 10**6) == list(range(10))


def test_rpg_event_commands_are_not_section_headings():
    source = ('===== Map026 Event 001 / 駅前広場 =====\n◆顔グラフィック：駅員フミカ（0）\n'
              '◆文章：本日の運行は終了しました。\n\n◆第二章\n夜が明けた。\n')
    doc = prepare(source, '.txt')
    units = {unit.text: unit for unit in translation._units(doc)[0]}
    line = next(unit for text, unit in units.items() if '運行' in text)
    assert translation._section(doc, line) == 'Map026 Event 001 / 駅前広場'
    assert translation._section(doc, units['夜が明けた。']) == '◆第二章'.strip(' =-#\t')


def test_the_parallel_probe_compares_sequential_and_concurrent_speed():
    from tools.benchmark_translation import parallel_probe

    class Client:
        def chat(self, model, messages, *, stats=None, **kwargs):
            time.sleep(.05)
            stats['eval_count'] = 100
            return 'ok'

    lines = []
    result = parallel_probe(Client(), 'm', 3, 'text', echo=lines.append)
    assert result['speedup'] > 1.5 and lines                   # 가짜 서버는 동시에 답하므로 빨라진다


def test_the_speaker_setup_before_event_text_reaches_the_prompt():
    source = ('===== Event 001 / 駅前広場 =====\n◆注釈：話者=駅員フミカ\n◆顔グラフィック：駅員フミカ（0）\n'
              '◆文章：本日の運行は終了しました。\n◆文章：切符をお持ちですか。\n'
              '◆顔グラフィック：老婦人サヨ（0）\n◆文章：ええ、持っていますよ。\n\n普通の文です。\n')
    doc = prepare(source, '.txt')
    units = {unit.text: unit for unit in translation._units(doc)[0]}
    def setup(word):
        return translation._setup(doc, next(unit for text, unit in units.items() if word in text))
    assert setup('運行') == '◆注釈：話者=駅員フミカ / ◆顔グラフィック：駅員フミカ（0）'
    assert setup('切符') == setup('運行')                       # 같은 메시지의 다음 줄
    assert setup('持っています') == '◆顔グラフィック：老婦人サヨ（0）'   # 화자가 바뀌면 그 설정만
    assert setup('普通') == ''                                  # 명령 줄이 아니면 없음
    assert setup('老婦人') == ''                                # 설정 명령 줄 자체에는 붙이지 않는다

    class Capture:
        def chat(self, model, messages, **kwargs):
            self.items = json.loads(messages[-1]['content'])['items']
            return json.dumps({'translations': [{'id': row['id'], 'text': '번역'} for row in self.items],
                               'new_terms': {}})

    client = Capture()
    items = [(i, unit) for i, unit in enumerate(translation._units(doc)[0])]
    translation._ask(client, 'm', items, _memory(), '한국어', 'natural', 'general', [], doc)
    setups = [row.get('setup') for row in client.items if '文章' in row['text'] or 'KEEP' in row['text']]
    sent = [row['setup'] for row in client.items if 'setup' in row]
    assert sent.count('◆注釈：話者=駅員フミカ / ◆顔グラフィック：駅員フミカ（0）') == 1   # 바뀔 때만 보낸다
    assert '◆顔グラフィック：老婦人サヨ（0）' in sent and setups



def test_short_dialogue_dedupe_uses_neighboring_context_only_for_short_lines():
    from services.tools.translation import _dedupe_key

    different = [
        Piece(0, 'Fine.', '\n'),
        Piece(1, 'I asked her to stay.', '\n'),
        Piece(2, 'Fine.', '\n'),
        Piece(3, 'She walked away.', '\n'),
    ]
    assert _dedupe_key(different, 0) == _dedupe_key(different, 2)
    assert _dedupe_key(different, 0, contextual=True) != _dedupe_key(different, 2, contextual=True)

    same_context = [
        Piece(0, 'I asked her to stay.', '\n'),
        Piece(1, 'Fine.', '\n'),
        Piece(2, 'She walked away.', '\n'),
        Piece(3, 'I asked her to stay.', '\n'),
        Piece(4, 'Fine.', '\n'),
        Piece(5, 'She walked away.', '\n'),
    ]
    assert _dedupe_key(same_context, 1, contextual=True) == _dedupe_key(same_context, 4, contextual=True)


def test_single_line_fallback_receives_recent_translation_context():
    from core.tools.translation import prepare
    from services.tools.translation import _translate_single
    from services.tools.translation_memory import TranslationMemory

    class Capture:
        def chat(self, model, messages, **kwargs):
            self.system = messages[0]['content']
            return json.dumps({'translation': '좋아.'}, ensure_ascii=False)

    memory = TranslationMemory()
    memory.target, memory.source_language = 'Korean', 'English'
    doc = prepare('Fine.\n', '.txt')
    unit = Piece(0, 'Fine.', '\n')
    client = Capture()
    recent = [{'before': 'I asked her to stay.', 'after': '그녀에게 남아 달라고 했다.'}]

    answer = _translate_single(client, 'm', (0, unit), memory, '한국어', doc, [{}], None,
                               lambda: None, set(), set(), think=False, recent=recent)
    assert answer == ['좋아.']
    assert 'recent_translations' in client.system
    assert 'I asked her to stay.' in client.system
