"""자막을 만들 때 인식 오류 교정: 용어집·대본 표기를 인식 힌트와 이름 교정에 쓰고, AI 원문 복원
(core.tools.restoration)으로 확정된 오류만 단어 시각을 지켜 고친다. 애매한 곳은 고치지 않고 알린다.
"""
import json

from core.tools import asr_review, speech
from core.tools.restoration import Finding
from core.tools.subtitles import parse
from test_subtitles import FakeTranslator, _service, _wav, fake_engine  # noqa: F401  (pytest fixture)

W = speech.Word


def _segment(*words):
    items, t = [], 0
    for word in words:
        items.append(W(t, t + 300, word))
        t += 330
    return speech.Segment(0, t, ''.join(words).strip(), tuple(items))


def test_names_spelled_almost_like_a_trusted_spelling_are_corrected_in_place():
    segment = _segment(' I', ' met', ' Katherine', ' and', ' Mark.')
    fixed, changes = asr_review.correct_names([segment], ['Catherine', 'Mary', 'Steel'])
    assert fixed[0].text == 'I met Catherine and Mark.'          # Mark/Mary는 다른 이름일 수 있다
    assert changes == ((660, 'Katherine', 'Catherine'),)
    assert [(w.start, w.end) for w in fixed[0].words] == [(w.start, w.end) for w in segment.words]
    # 소문자 낱말·두 표기가 똑같이 비슷한 경우는 건드리지 않는다
    assert asr_review.correct_names([_segment(' the', ' steal')], ['Steel'])[1] == ()
    assert asr_review.correct_names([_segment(' Jon')], ['John', 'Joan'])[1] == ()


def test_retext_keeps_word_times_for_unchanged_words():
    segment = _segment(' I', ' met', ' Katherine', ' at', ' the', ' station.')
    changed = asr_review.retext(segment, 'I met Catherine at the train station.')
    assert changed.text == 'I met Catherine at the train station.'
    assert [w.text for w in changed.words] == [' I', ' met', ' Catherine', ' at', ' the', ' train', ' station.']
    assert changed.words[0].start == 0 and changed.words[2].start == 660
    assert all(a.end <= b.start for a, b in zip(changed.words, changed.words[1:]))
    japanese = speech.Segment(0, 2000, '東京にいきます', (W(0, 500, '東京'), W(500, 800, 'に'), W(800, 2000, 'いきます')))
    assert [w.text for w in asr_review.retext(japanese, '東京に行きます').words] == ['東京', 'に', '行きます']


def test_trusted_terms_come_from_the_glossary_and_the_script():
    from services.tools.subtitles import fits_language, trusted_terms
    glossary, characters = trusted_terms('Katherine = 캐서린\n도쿄 = Tokyo\n# 주석', 'STEEL\nHi Brick.\n\nBRICK\nHey.\n')
    assert glossary == ['Katherine', '도쿄'] and characters[:2] == ['Steel', 'Brick']
    assert fits_language('Katherine', 'en') and fits_language('Katherine', 'ko')
    assert fits_language('도쿄', 'ko') and not fits_language('도쿄', 'ja') and not fits_language('Katherine', 'auto')
    assert asr_review.recognition_hint(['Steel', 'Brick', 'Katherine']) == 'Steel, Brick, Katherine.'


class RestoringTranslator(FakeTranslator):
    """원문 복원 계약만 지키는 가짜: 'subtitles'를 'subtitle rules'로 고치는 확정 교정과 보류 하나를 낸다."""
    def __init__(self, fail=False):
        super().__init__()
        self.requests, self.fail = [], fail

    def review_source(self, model, requests, *, language='', cancelled=None, progress=None):
        if self.fail:
            raise RuntimeError('model not installed')
        self.requests.append(requests)
        found = []
        for shown in requests:
            rows = []
            for item in shown['segments']:
                if 'welcome' in item['text']:
                    rows.append(Finding(item['id'], 'homophone', 'welcome', 'welcome back', 'confirmed', 'glossary'))
                if 'rules' in item['text']:
                    rows.append(Finding(item['id'], 'proper_noun', 'rules', 'Rules', 'hold', 'none'))
            found.append(rows)
            if progress:
                progress(len(found), len(requests))
        return found


def test_ai_restoration_fixes_confirmed_errors_and_lists_the_rest(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    media = _wav(tmp_path / 'show.wav')
    translator = RestoringTranslator()
    service = _service(tmp_path, fake_engine, translator)
    options = Options(model='large-v3-turbo', language='English', glossary='Hello = 안녕', restore_model='m')
    result = service.make(media, options)
    texts = ' '.join(cue.text for cue in parse(result.outputs[0].read_text(encoding='utf-8-sig')))
    assert 'welcome back to the show' in texts and 'rules' in texts           # 보류는 고치지 않는다
    assert result.restored == ((0, 'welcome', 'welcome back', 'homophone'),)
    assert [flag[3] for flag in result.restore_flags] == ['hold']
    assert any(reason == 'AI suggests a check' for _n, reason in result.review)
    shown = translator.requests[0][0]
    assert shown['glossary'] == [{'term': 'Hello'}] and len(shown['segments']) == 2
    # 용어집 표기를 인식 힌트로 넘겼다(음성 언어를 골랐을 때)
    calls = [json.loads(line) for path in (tmp_path / 'user_data').rglob('*.calls') for line in path.read_text().splitlines()]
    assert any('Hello.' in ' '.join(call) for call in calls)
    # 다시 만들면 보관한 답을 쓴다(모델에 다시 묻지 않는다)
    result.outputs[0].unlink()
    again = service.make(media, options)
    assert again.restored == result.restored and len(translator.requests) == 1


def test_no_evidence_means_no_ai_restoration_and_a_missing_model_is_not_fatal(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    translator = RestoringTranslator()
    result = _service(tmp_path, fake_engine, translator).make(
        _wav(tmp_path / 'a.wav'), Options(model='large-v3-turbo', restore_model='m'))
    assert translator.requests == [] and result.restored == ()                  # 대본도 용어집도 없다
    failing = RestoringTranslator(fail=True)
    result = _service(tmp_path, fake_engine, failing).make(
        _wav(tmp_path / 'b.wav'), Options(model='large-v3-turbo', glossary='Show = 쇼', restore_model='m'))
    assert result.outputs and result.restore_note == 'model not installed'


def test_with_a_script_only_unscripted_speech_is_reviewed_with_nearby_script_lines(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    media = _wav(tmp_path / 'show.wav')
    script = tmp_path / 'show.txt'
    script.write_text('HOST\nHello, and WELCOME to the show!\n', encoding='utf-8')
    translator = RestoringTranslator()
    result = _service(tmp_path, fake_engine, translator).make(
        media, Options(model='large-v3-turbo', script=str(script), restore_model='m'))
    sent = [item['text'] for requests in translator.requests for shown in requests for item in shown['segments']]
    assert sent == ['Today we talk about subtitles, and why rules matter.']       # 대본에 없는 말만
    shown = translator.requests[0][0]
    assert shown['script'] == ['Hello, and WELCOME to the show!'] and shown['characters'] == ['Host']
    assert result.restore_flags and result.unscripted


def test_report_lists_corrections():
    from apps_report import report
    from services.tools.subtitles import Result
    result = Result(None, (), 'en', 'English', (), '', names_fixed=((0, 'Katherine', 'Catherine'),),
                    restored=((61000, 'welcome', 'welcome back', 'homophone'),),
                    restore_flags=((62000, 'rules', 'Rules', 'hold'),))
    text = report(result)
    assert '용어집·대본 표기로 맞춘 이름 1곳: Katherine → Catherine' in text
    assert 'AI 인식 교정 1곳: 00:01:01 welcome → welcome back(같은 소리 다른 말)' in text
    assert 'AI가 확인을 권한 곳 1곳(고치지 않음): 00:01:02 rules' in text


def test_confirmed_corrections_without_evidence_are_only_flagged(tmp_path, fake_engine):
    """모의 검증: 작은 모델이 구어 '그쵸'를 근거 없이 '그렇죠'로 '확정'했다. 근거 없는 교정은 반영하지 않는다."""
    from services.tools.subtitles import Options

    class Ungrounded(RestoringTranslator):
        def review_source(self, model, requests, **kwargs):
            self.requests.append(requests)
            return [[Finding(item['id'], 'typo', 'welcome', 'welcomes', 'confirmed', 'none')
                     for item in shown['segments'] if 'welcome' in item['text']]
                    + [Finding(item['id'], 'typo', 'rules', 'rules', 'hold', 'none')       # 바꿀 것 없음
                       for item in shown['segments'] if 'rules' in item['text']]
                    for shown in requests]

    result = _service(tmp_path, fake_engine, Ungrounded()).make(
        _wav(tmp_path / 'show.wav'), Options(model='large-v3-turbo', glossary='Show = 쇼', restore_model='m'))
    assert result.restored == () and [flag[1:] for flag in result.restore_flags] == [('welcome', 'welcomes', 'hold')]


def test_requests_pack_short_segments_and_skip_letterless_ones():
    from services.tools.subtitles import RESTORE_BATCH, restoration_requests
    short = [_segment(' Hi', ' Bob.') for _ in range(50)]
    short[3] = _segment(' ♪', ' 123')
    requests = restoration_requests(short, range(50))
    assert sum(len(shown['segments']) for shown, _ids in requests) == 49          # ♪·숫자만 있는 구간은 묻지 않는다
    assert len(requests) == 3 and all(len(shown['segments']) <= RESTORE_BATCH for shown, _ids in requests)
    long = [_segment(*(' word',) * 40) for _ in range(10)]                     # 구간 글 200자씩
    assert [len(shown['segments']) for shown, _ids in restoration_requests(long, range(10))] == [4, 4, 2]


def test_particles_and_possessives_after_a_name_are_kept():
    """'김민수가'를 '김민수'와 비슷한 오타로 보고 조사를 지웠다."""
    def fixed(terms, *words):
        return asr_review.correct_names([_segment(*words)], terms)[0][0].text
    assert fixed(['김민수'], ' 김민수가', ' 왔어요') == '김민수가 왔어요'
    assert fixed(['김민수'], ' 김민수씨를', ' 봤어요') == '김민수씨를 봤어요'
    assert fixed(['iPhone'], ' iPhone이', ' 좋아요') == 'iPhone이 좋아요'
    assert fixed(['Johnson'], " Johnson's", ' car') == "Johnson's car"
    assert fixed(['Smith'], ' The', ' Smiths', ' left.') == 'The Smiths left.'
    # 이름이 틀렸으면 이름만 고치고 뒤에 붙은 말은 지킨다
    assert fixed(['Catherine'], " Katherine's", ' car') == "Catherine's car"
    assert fixed(['한국과학기술원'], ' 한국과학기슬원에서', ' 만나요') == '한국과학기술원에서 만나요'
    # 조사처럼 끝나지만 이름의 일부인 글자는 두 번 붙거나 떨어지지 않는다
    assert fixed(['제주특별자치도'], ' 제주특벌자치도', ' 여행') == '제주특별자치도 여행'
