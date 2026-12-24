"""이미 번역된 앞 회차의 줄거리·말투·이름 표기를 다음 회차 번역이 이어받는지(네트워크 없이)."""
import json

import pytest

from core.tools.subtitles import Cue, to_srt
from services.tools import translation_reference as reference
from test_translation_speed import _service

NAMES = {'佐藤': '사토', '高橋': '다카하시'}


class Model:
    """지난 번역에서 이름 표기를 읽고, 문서 메모리에 있는 표기로 번역하는 가짜 모델.
    표기를 따로 받지 못하면 이름을 '좌등'으로 잘못 옮긴다(이어받지 않으면 표기가 갈리는 상황)."""
    def __init__(self, terms=None, planned=None):
        self.terms, self.planned, self.calls = NAMES if terms is None else terms, planned, []

    def chat(self, _name, messages, **_options):
        data = json.loads(messages[-1]['content'])
        kind = next((kind for key, kind in (('published_lines', 'terms'), ('distributed_samples', 'plan'),
                                            ('recent_translation', 'story'), ('review', 'review'),
                                            ('items', 'translate')) if key in data), 'other')
        self.calls.append((kind, data))
        if kind == 'terms':
            return json.dumps({'terms': self.terms}, ensure_ascii=False)
        if kind == 'plan':
            return json.dumps({'summary': 'story', 'style': 'plain', 'speakers': {},
                               'terms': self.planned or {'佐藤': '좌등'}}, ensure_ascii=False)
        if kind == 'story':
            return json.dumps({'summary': (data['previous_summary'] + ' 다음').strip()}, ensure_ascii=False)
        if kind == 'review':
            return json.dumps({'reviews': [{'source': row['source'], 'status': 'keep'} for row in data['review']]},
                              ensure_ascii=False)
        if kind != 'translate':
            return '{}'
        terms = json.loads(data['document_memory'])['terminology']
        return json.dumps({'translations': [{'id': row['id'], 'text': _korean(row['text'], terms)}
                                            for row in data['items']]}, ensure_ascii=False)

    def of(self, kind):
        return [data for name, data in self.calls if name == kind]


def _korean(text, terms):
    for source in NAMES:
        text = text.replace(source, terms.get(source, NAMES[source]))
    return text.replace('は笑った。', '는 웃었다.').replace('は走った。', '는 달렸다.').replace('回', '번')


def _original(count=6):
    return ''.join('佐藤は笑った。%d回\n高橋は走った。%d回\n' % (i, i) for i in range(1, count))


def _translated(count=6):
    return _korean(_original(count), NAMES)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def _new(tmp_path, name='3화.txt'):
    return _write(tmp_path / name, '佐藤は走った。\n佐藤は笑った。\n')


# ── 앞 회차 찾기 ──
def test_earlier_translated_episodes_are_found_by_number(tmp_path):
    for name, text in (('1화.txt', _original()), ('1화.ko.txt', _translated()), ('2화.txt', _translated()),
                       ('2화.ja.txt', _original()), ('4화.ko.txt', _translated()), ('외전 1화.ko.txt', _translated()),
                       ('10화.ko.txt', _translated())):
        _write(tmp_path / name, text)
    found = reference.find_previous(_new(tmp_path), 'Korean')
    assert [path.name for path in found] == ['1화.ko.txt', '2화.txt']       # 번역본이 원본 이름을 써도 찾는다
    assert [path.name for path in reference.find_previous(tmp_path / '3화.mkv', 'Korean')] == []


def test_earlier_translated_folders_are_found(tmp_path):
    _write(tmp_path / '작품 1기.ko' / '1.txt', _translated())
    (tmp_path / '작품 2기').mkdir()
    assert [path.name for path in reference.find_previous(tmp_path / '작품 2기', 'Korean')] == ['작품 1기.ko']


# ── 원문 짝 ──
@pytest.mark.parametrize('original,translated', [('1화.txt', '1화.ko.txt'), ('1화.ja.txt', '1화.txt'),
                                                 ('작품/1화.txt', '작품.ko/1화.txt')])
def test_the_original_is_paired_with_its_translation(tmp_path, original, translated):
    source, answer = _write(tmp_path / original, _original()), _write(tmp_path / translated, _translated())
    episode = reference.load([(answer, None)], 'Korean').episodes[0]
    assert episode.original == source
    assert episode.pairs[0] == ('佐藤は笑った。1回', '사토는 웃었다.1번')


def test_subtitles_split_differently_are_paired_by_time(tmp_path):
    _write(tmp_path / 'a1.ja.srt', to_srt([Cue(0, 4000, ('佐藤は笑った。',)), Cue(5000, 7000, ('高橋は走った。',))]))
    answer = _write(tmp_path / 'a1.srt', to_srt([Cue(0, 1900, ('사토는',)), Cue(2000, 4000, ('웃었다.',)),
                                                 Cue(5000, 7000, ('다카하시는', '달렸다.'))]))
    pairs = reference.load([(answer, None)], 'Korean').episodes[0].pairs
    assert pairs == (('佐藤は笑った。', '사토는 웃었다.'), ('高橋は走った。', '다카하시는 달렸다.'))


def test_a_file_that_is_not_in_the_target_language_is_refused(tmp_path):
    wrong = _write(tmp_path / '1화.txt', _original())
    with pytest.raises(ValueError, match='previous translation'):
        _service(tmp_path, Model()).translate_file(_new(tmp_path), model='m:1', reference=[wrong])


# ── 파일 번역 ──
def test_the_next_episode_keeps_the_names_story_and_last_lines(tmp_path):
    _write(tmp_path / '1화.txt', _original())
    previous = _write(tmp_path / '1화.ko.txt', _translated())
    model = Model()
    phases = []
    result = _service(tmp_path, model).translate_file(
        _new(tmp_path), model='m:1', reference=[previous], phase=lambda key, done, total: phases.append(key))
    assert result.text == '사토는 달렸다.\n사토는 웃었다.\n'
    assert result.reference == ('1화.ko.txt',) and 'reference' in phases
    assert '高橋' not in result.glossary                                    # 새 회차에 없는 이름은 넣지 않는다
    plan = model.of('plan')[0]['previous_episodes']
    assert plan['established_terms'] == {'佐藤': '사토'} and '사토는 웃었다.1번' in plan['translated_lines']
    first = model.of('translate')[0]
    assert json.loads(first['document_memory'])['story_so_far'] == '다음'
    assert first['recent_translations'][-1]['after'] == '다카하시는 달렸다.5번'


def test_without_a_reference_nothing_changes(tmp_path):
    model = Model()
    result = _service(tmp_path, model).translate_file(_new(tmp_path), model='m:1')
    assert result.text.startswith('좌등') and result.reference == ()
    assert not model.of('terms') and 'previous_episodes' not in model.of('plan')[0]


def test_a_form_the_earlier_translation_never_used_is_not_accepted(tmp_path):
    _write(tmp_path / '1화.txt', _original())
    previous = _write(tmp_path / '1화.ko.txt', _translated())
    model = Model(terms={'佐藤': '사또'})
    result = _service(tmp_path, model).translate_file(_new(tmp_path), model='m:1', reference=[previous])
    assert model.of('plan')[0]['previous_episodes']['established_terms'] == {}
    assert result.glossary['佐藤'] == '좌등'


def test_a_translation_alone_still_guides_the_plan(tmp_path):
    previous = _write(tmp_path / '받은 번역.txt', _translated())
    model = Model(planned={'佐藤': '사토'})
    result = _service(tmp_path, model).translate_file(_new(tmp_path), model='m:1', reference=[previous],
                                                      pre_review=True)
    assert not model.of('terms')                                            # 원문이 없으면 짝을 묻지 않는다
    assert model.of('plan')[0]['previous_episodes']['translated_lines']
    assert result.glossary['佐藤'] == '사토'
    assert not model.of('review')                                           # 지난 번역의 표기는 다시 검토하지 않는다
    assert '佐藤' in result.revision['reviewed']


def test_an_interrupted_job_resumes_with_what_it_inherited(tmp_path):
    _write(tmp_path / '1화.txt', _original())
    previous = _write(tmp_path / '1화.ko.txt', _translated())
    path = _write(tmp_path / '3화.txt', ''.join('佐藤は走った。%d回\n' % i for i in range(1, 51)))
    model = Model()
    with pytest.raises(InterruptedError):
        _service(tmp_path, model).translate_file(path, model='m:1', reference=[previous],
                                                 cancelled=lambda: bool(model.of('translate')))
    again = Model()
    result = _service(tmp_path, again).translate_file(path, model='m:1', reference=[previous])
    assert not again.of('terms') and not again.of('story') and not again.of('plan')
    assert '좌등' not in result.text and '佐藤' in result.revision['reviewed']


# ── 폴더 번역 ──
def test_a_new_episode_added_to_a_finished_folder_reads_the_finished_ones(tmp_path):
    folder = tmp_path / '작품'
    _write(folder / '1화.txt', _original())
    _write(folder / '10화.txt', _original())
    _write(tmp_path / '작품.ko' / '1화.txt', _translated())
    _write(tmp_path / '작품.ko' / '10화.txt', _translated())
    _write(folder / '2화.txt', '佐藤は走った。\n')
    model = Model()
    result = _service(tmp_path, model).translate_folder(folder, model='m:1')
    assert (tmp_path / '작품.ko' / '2화.txt').read_text(encoding='utf-8') == '사토는 달렸다.\n'
    assert result.reference == ('1화.txt', '10화.txt')                       # 표기는 모든 회차에서
    first = json.loads(model.of('translate')[0]['document_memory'])
    assert first['story_so_far'] == '다음'                                   # 줄거리는 앞 회차(1화)까지만


def test_a_finished_folder_asks_nothing_about_earlier_episodes(tmp_path):
    folder = tmp_path / '작품'
    _write(folder / '1화.txt', _original())
    _write(tmp_path / '작품.ko' / '1화.txt', _translated())
    model = Model()
    _service(tmp_path, model).translate_folder(folder, model='m:1')
    assert not model.of('terms') and not model.of('story')


@pytest.mark.parametrize('shared', [True, False])
def test_a_folder_follows_the_previous_season(tmp_path, shared):
    _write(tmp_path / '1기' / '1화.txt', _original())
    _write(tmp_path / '1기.ko' / '1화.txt', _translated())
    for name in ('1화.txt', '2화.txt'):
        _write(tmp_path / '2기' / name, '佐藤は走った。\n佐藤は笑った。\n')
    model = Model()
    _service(tmp_path, model).translate_folder(tmp_path / '2기', model='m:1', shared_context=shared,
                                               reference=[tmp_path / '1기.ko'])
    for name in ('1화.txt', '2화.txt'):
        assert (tmp_path / '2기.ko' / name).read_text(encoding='utf-8') == '사토는 달렸다.\n사토는 웃었다.\n'
    stories = [data for data in model.of('story') if any('사토는 웃었다.1번' == row['translation']
                                                          for row in data['recent_translation'])]
    assert len(stories) == 1                                                # 지난 줄거리는 한 번만 요약한다


# ── 자막 번역 ──
def test_the_subtitle_tool_hands_the_reference_to_the_translator(tmp_path):
    from services.tools.subtitles import Translate
    from test_subtitles import FakeTranslator, _service as subtitle_service
    path = _write(tmp_path / '2화.srt', to_srt([Cue(0, 2000, ('Hello there my friend',))]))
    translator = FakeTranslator()
    service = subtitle_service(tmp_path, None, translator)
    service.review_many([path], None, sync=False, translate=Translate('한국어', 'm:1', reference=('1화.ko.srt',)))
    assert translator.calls[0]['reference'] == ('1화.ko.srt',)


# ── 화면 ──
pytest.importorskip('tkinter')
from test_desktop_ui import pump, ui  # noqa: E402,F401  (실제 Tk 창 fixture를 함께 쓴다)


def test_the_translation_screen_offers_and_uses_the_earlier_episodes(ui, tmp_path):
    w, svc, _ = ui
    model = Model()
    svc.translator = _service(tmp_path, model)
    svc.translator.local_models = lambda: ['m:1']
    works = tmp_path / 'works'
    _write(works / '1화.txt', _original())
    _write(works / '1화.ko.txt', _translated())
    path = _new(works)
    w.navigate('tools'); w.open_tool('translate')
    pump(w, lambda: w.translation_model.get() == 'm:1', timeout=5)
    picker = w.translation_reference
    w.translation_path.set(str(path)); w.analyze_translation_file()
    pump(w, lambda: '1화.ko.txt' in picker.note.cget('text'), timeout=5)
    assert not picker.paths and picker.accept.winfo_manager()                # 알려 주기만 하고 쓰지는 않는다
    picker.accept.invoke()
    pump(w, lambda: '1개 회차' in picker.note.cget('text'), timeout=5)
    assert '원문도 찾음' in picker.note.cget('text') and not picker.accept.winfo_manager()
    w.start_translation()
    pump(w, lambda: '번역 완료' in w.translation_status.get(), timeout=15)
    assert (works / '3화.ko.txt').read_text(encoding='utf-8') == '사토는 달렸다.\n사토는 웃었다.\n'
    assert '이전 회차 참고 1개\n1화.ko.txt' in w.translation_memory_text.get('1.0', 'end')
    other = _write(works / '다른 작품.txt', '高橋は走った。\n')              # 다른 원본: 고른 번역본을 비운다
    w.translation_path.set(str(other)); w.analyze_translation_file()
    assert not picker.paths and picker.text.get() == ''


def test_the_screen_says_when_the_chosen_file_is_not_a_translation(ui, tmp_path):
    w, svc, _ = ui
    w.navigate('tools'); w.open_tool('translate')
    w.translation_reference.use([str(_write(tmp_path / '1화.txt', _original()))])
    pump(w, lambda: '참고할 수 없습니다' in w.translation_reference.note.cget('text'), timeout=5)
    assert '번역된 파일이나 폴더를 고르세요' in w.translation_reference.note.cget('text')


def test_the_subtitle_screen_finds_the_earlier_translated_subtitle(ui, tmp_path):
    w, svc, _ = ui
    cues = [Cue(0, 2000, ('사토는 웃었다.',))]
    _write(tmp_path / '1화.srt', to_srt(cues))
    path = _write(tmp_path / '2화.srt', to_srt([Cue(0, 2000, ('佐藤は笑った。',))]))
    w.navigate('tools'); w.open_tool('subtitles')
    w.subtitle_mode.set('review')
    w.subtitle_path.set(str(path)); w.analyze_subtitle_input()
    pump(w, lambda: '1화.srt' in w.subtitle_reference.note.cget('text'), timeout=5)
    w.subtitle_reference.accept.invoke()
    w.subtitle_translate.set(True)
    assert w.subtitle_reference.paths == (str(tmp_path / '1화.srt'),)
    assert '이전 회차 참고' in w.subtitle_folds.sections['translate']._hint.cget('text')
