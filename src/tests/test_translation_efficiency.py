"""번역 처리 효율: 같은 요청 되풀이 줄이기, 글자 없는 줄의 오검수, 줄바꿈 종류별 이어지는 줄."""
import json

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
