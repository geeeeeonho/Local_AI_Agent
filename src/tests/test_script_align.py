"""대본으로 시간 맞추기: 글은 대본 그대로, 시각만 음성 인식에서.

인식은 틀린 글자·빠진 낱말·대본에 없는 말(애드리브)이 섞인다. 대본 줄 순서와 맞는 글자 조각만
증거로 써서 시각을 정하고, 못 찾은 줄은 앞뒤 사이에 놓은 뒤 검토 목록에 알린다.
"""
import random
import time

import pytest

from core.tools.script_align import align, script_lines
from core.tools.subtitles import Word, build_cues, parse, rules_for, validate
from test_subtitles import _service, _wav, fake_engine  # noqa: F401  (pytest fixture)


def _spoken(text, start=0, step=400, typo=None):
    """띄어 쓰는 언어의 인식 단어. typo={낱말: 잘못 들은 글}."""
    words, t = [], start
    for word in text.split():
        words.append(Word(t, t + step - 50, ' ' + (typo or {}).get(word, word)))
        t += step
    return words, t


def test_script_text_is_kept_and_each_line_starts_its_own_cue():
    heard, _ = _spoken('hello there how are you doing today i am fine thanks', typo={'doing': 'doin'})
    placed = align('HELLO THERE!\nHow are you doing today?\nI\'m fine, thanks.', heard)
    cues = build_cues(placed.words, rules_for('en'), boundaries=placed.boundaries)
    # 짧은 첫 줄도 다음 줄과 합치지 않는다(대본 한 줄 = 새 큐)
    assert [cue.text for cue in cues] == ['HELLO THERE!', 'How are you doing today?', "I'm fine, thanks."]
    assert cues[1].start == 800 and placed.missed == ()


def test_stage_directions_and_blank_lines_are_left_out_and_subtitles_can_be_scripts():
    assert script_lines('[문이 열린다]\n\n  안녕   하세요 \n(웃음)\n잘 가') == ['안녕 하세요', '잘 가']
    srt = '1\n00:00:01,000 --> 00:00:02,000\n첫 줄\n둘째 줄\n\n2\n00:00:03,000 --> 00:00:04,000\n다음\n'
    assert script_lines(srt) == ['첫 줄 둘째 줄', '다음']


def test_lines_not_in_the_speech_are_placed_between_their_neighbours_and_reported():
    heard, end = _spoken('one two three four')
    more, _ = _spoken('seven eight nine ten', start=end + 2000)
    placed = align('one two three four\nfive six\nseven eight nine ten', heard + more)
    assert placed.missed == (2,)
    starts = [placed.words[index].start for index in placed.line_starts]
    assert starts[0] < starts[1] < starts[2] == end + 2000       # 순서는 지키고, 들은 줄은 제자리


def test_japanese_without_spaces_and_a_misheard_word_at_a_line_start():
    heard = [Word(0, 800, 'こんにちは'), Word(800, 820, '。'), Word(1500, 1800, '切り'), Word(1800, 1900, 'の'),
             Word(1900, 2100, '街'), Word(2100, 2200, 'へ'), Word(2200, 2700, '行こう')]
    placed = align('こんにちは！\n霧の街へ行こう', heard, spaced=False)
    cues = build_cues(placed.words, rules_for('ja'), boundaries=placed.boundaries)
    assert [cue.text for cue in cues] == ['こんにちは！', '霧の街へ行こう']
    # 못 알아들은 줄 첫 글자는 앞 줄 끝이 아니라 그 줄의 다음 글자 바로 앞에 놓는다
    assert cues[1].start > 1000


def test_a_script_for_another_recording_is_refused():
    heard, _ = _spoken('completely different words were spoken in this recording')
    with pytest.raises(ValueError, match='does not match'):
        align('가나다라 마바사\n아자차카', heard)


def test_long_scripts_with_noise_intro_and_ad_libs_stay_in_order_and_fast():
    """흔한 글자가 수천 번 나오는 긴 대본: 묶음 단위로 맞춰 길이에 거의 비례해 끝난다."""
    random.seed(7)
    syllables = '가나다라마바사아자차카타파하고노도로모보소오조초코토포호구누두루무부수우주'
    word = lambda: ''.join(random.choice(syllables) for _ in range(random.randint(2, 5)))
    lines = [' '.join(word() for _ in range(random.randint(3, 7))) + '.' for _ in range(600)]
    heard, t, truth = [], 0, {}
    noisy = lambda text: ''.join(c if random.random() > 0.08 else random.choice(syllables) for c in text)
    intro, t = _spoken(' '.join(word() for _ in range(300)))                   # 대본 앞 긴 인사말
    heard += intro
    for index, line in enumerate(lines):
        if index in (50, 51, 52):
            continue                                                            # 대본에 있지만 말하지 않음
        truth[index] = t
        spoken, t = _spoken(noisy(line), start=t)
        heard += spoken
        t += 400
        if index == 100:                                                        # 대본에 없는 애드리브
            extra, t = _spoken(' '.join(word() for _ in range(40)), start=t)
            heard += extra
    began = time.monotonic()
    placed = align('\n'.join(lines), heard)
    assert time.monotonic() - began < 5
    # 말하지 않은 세 줄은 반드시, 그 밖에는 인식이 크게 틀린 짧은 줄만 검토로 알린다
    assert {51, 52, 53} <= set(placed.missed) and len(placed.missed) <= 6
    errors = sorted(abs(placed.words[placed.line_starts[i]].start - start) for i, start in truth.items())
    assert errors[len(errors) // 2] == 0 and errors[-1] < 2000
    times = [word.start for word in placed.words]
    assert times == sorted(times)


def test_cue_merging_still_works_without_a_script():
    # 경계가 없으면 예전처럼 짧은 큐를 이웃에 합친다
    words = [Word(0, 300, ' Hi.'), Word(330, 2000, ' Then we go home now')]
    assert len(build_cues(words, rules_for('en'))) == 1


def test_the_subtitle_service_uses_the_script_text_with_recognized_times(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    media = _wav(tmp_path / 'show.wav')
    old = '1\n00:00:00,000 --> 00:00:01,000\nこんにちは、番組へようこそ。\n'
    (tmp_path / 'show.srt').write_text(old, encoding='utf-8')
    script = tmp_path / 'script.txt'
    script.write_text('[Music]\nHello, and WELCOME to the show!\nToday we talk about subtitles.\n'
                      'And why rules matter.\nThis line is never said.\n', encoding='utf-8')
    service = _service(tmp_path, fake_engine)
    batch = service.make_many([media], Options(model='large-v3-turbo', script=str(script)))
    assert not batch.skipped                          # 옆에 인식 자막이 있어도 대본으로 새로 만든다
    result = batch.results[0][1]
    cues = parse(result.outputs[0].read_text(encoding='utf-8-sig'))
    # 대본 자막이 원래 이름을 쓰고, 있던 자막은 '원본 이름으로 저장'과 같은 규칙으로 보관한다
    assert result.outputs[0].name == 'show.srt' and not (tmp_path / 'show (2).srt').exists()
    assert result.set_aside == (tmp_path / 'show.ja.srt',)
    assert (tmp_path / 'show.ja.srt').read_text(encoding='utf-8') == old
    assert [cue.text for cue in cues][:3] == ['Hello, and WELCOME to the show!', 'Today we talk about subtitles.',
                                             'And why rules matter.']
    assert cues[1].start >= 1900 and validate(cues, rules_for('en')).ok
    assert result.script_missed == (4,) and any(reason == 'script line not heard' for _n, reason in result.review)
    assert result.removed == ()


def test_an_existing_subtitle_of_unknown_language_is_kept_as_og_and_numbers_are_added(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    media = _wav(tmp_path / 'show.wav')
    for name in ('show.srt', 'show.og.srt'):
        (tmp_path / name).write_text('1\n00:00:00,000 --> 00:00:01,000\n12345\n', encoding='utf-8')
    script = tmp_path / 'script.txt'
    script.write_text('Hello and welcome to the show.\n', encoding='utf-8')
    result = _service(tmp_path, fake_engine).make(media, Options(model='large-v3-turbo', script=str(script)))
    assert result.outputs == (tmp_path / 'show.srt',)
    assert result.set_aside == (tmp_path / 'show.og (2).srt',)
    assert 'Hello and welcome' in (tmp_path / 'show.srt').read_text(encoding='utf-8-sig')


def test_with_translation_the_translated_subtitle_takes_the_name_by_the_same_rule(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    media = _wav(tmp_path / 'show.wav')
    old = '1\n00:00:00,000 --> 00:00:01,000\n안녕하세요, 방송에 오신 것을 환영합니다.\n'
    (tmp_path / 'show.srt').write_text(old, encoding='utf-8')
    script = tmp_path / 'script.txt'
    script.write_text('Hello and welcome to the show.\nToday we talk about subtitles.\n', encoding='utf-8')
    result = _service(tmp_path, fake_engine).make(
        media, Options(model='large-v3-turbo', script=str(script)),
        translate=Translate(target='한국어', model='m:1', main_name=True))
    assert result.outputs == (tmp_path / 'show.en.srt',)          # 대본(원어) 자막
    assert result.translated_outputs == (tmp_path / 'show.srt',)  # 번역 자막이 원래 이름
    assert result.set_aside == (tmp_path / 'show.ko.srt',)        # 있던 한국어 자막은 보관
    assert (tmp_path / 'show.ko.srt').read_text(encoding='utf-8') == old


def test_a_script_is_checked_before_the_long_recognition_starts(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    media = _wav(tmp_path / 'show.wav')
    empty = tmp_path / 'empty.txt'
    empty.write_text('[지문만]\n\n', encoding='utf-8')
    service = _service(tmp_path, fake_engine)
    with pytest.raises(ValueError, match='no lines'):
        service.make(media, Options(model='large-v3-turbo', script=str(empty)))
    assert not list((tmp_path / 'user_data').rglob('*.calls'))      # 인식은 시작하지 않았다
    with pytest.raises(ValueError, match='one media file'):
        service.make_many([media, media], Options(model='large-v3-turbo', script=str(empty)))


# ── 여러 파일: 대본 폴더 ──
def test_scripts_are_matched_by_relative_path_then_by_a_unique_name(tmp_path):
    from services.tools.subtitles import match_scripts
    media_root, scripts = tmp_path / 'media', tmp_path / 'scripts'
    for name in ('1장/1화.mp4', '1장/2화.mp4', '3화.wav', '4화.wav', '5화.wav'):
        (media_root / name).parent.mkdir(parents=True, exist_ok=True); (media_root / name).write_bytes(b'')
    for name in ('1장/1화.srt', '1장/1화.txt', '2화.txt', 'x/4화.txt', 'y/4화.txt', '.숨김/5화.txt'):
        (scripts / name).parent.mkdir(parents=True, exist_ok=True); (scripts / name).write_text('a', encoding='utf-8')
    found = match_scripts(sorted(media_root.rglob('*.*')), scripts, media_root)
    named = {path.name: (value.relative_to(scripts).as_posix() if value else None) for path, value in found.items()}
    assert named == {'1화.mp4': '1장/1화.txt',      # 같은 상대 경로, .txt가 .srt보다 먼저
                     '2화.mp4': '2화.txt',          # 상대 경로는 다르지만 이름이 하나뿐
                     '3화.wav': None,               # 대본 없음
                     '4화.wav': None,               # 같은 이름이 두 곳: 어느 것인지 모른다
                     '5화.wav': None}               # 숨김 폴더는 보지 않는다


def test_a_folder_of_media_uses_each_files_script_and_skips_the_rest(tmp_path, fake_engine):
    from services.tools.subtitles import Options
    media = tmp_path / 'media'; media.mkdir()
    first, second, third = (_wav(media / name) for name in ('ep1.wav', 'ep2.wav', 'ep3.wav'))
    (media / 'ep3.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nmade before\n', encoding='utf-8')
    extra = _wav(media / 'ep4.wav')
    scripts = tmp_path / 'scripts'; scripts.mkdir()
    (scripts / 'ep1.txt').write_text('Hello and welcome to the show.\n', encoding='utf-8')
    (scripts / 'ep2.txt').write_text('Today we talk about subtitles.\nAnd why rules matter.\n', encoding='utf-8')
    batch = _service(tmp_path, fake_engine).make_many([first, second, third, extra],
                                                      Options(model='large-v3-turbo', script=str(scripts)))
    assert [path.name for path, _ in batch.results] == ['ep1.wav', 'ep2.wav']
    assert [result.script for _, result in batch.results] == [str(scripts / 'ep1.txt'), str(scripts / 'ep2.txt')]
    assert 'Today we talk about subtitles.' in (media / 'ep2.srt').read_text(encoding='utf-8-sig')
    assert [path.name for path, _ in batch.skipped] == ['ep3.wav']     # 지난번에 만든 자막이 있음
    assert [path.name for path in batch.unmatched] == ['ep4.wav']      # 대본 없음


# ── 영상·음성 이름 번역 ──
class NamingTranslator:
    """FakeTranslator + 이름 번역(파일 번역 도구의 translated_names 계약)."""
    def __init__(self, names):
        from test_subtitles import FakeTranslator
        self.inner, self.names, self.asked = FakeTranslator(), names, []

    def translate_file(self, *args, **kwargs):
        return self.inner.translate_file(*args, **kwargs)

    def translated_names(self, paths, model, target, *, terms=None, cancelled=None):
        self.asked += [path.name for path in paths]
        return {path: self.names.get(path.stem) for path in paths}

    def abort(self):
        pass


def test_the_media_file_takes_the_translated_name_and_its_subtitles_follow(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    media = _wav(tmp_path / 'the show.wav')
    translator = NamingTranslator({'the show': '그 방송'})
    result = _service(tmp_path, fake_engine, translator).make(
        media, Options(model='large-v3-turbo'),
        translate=Translate(target='한국어', model='m:1', main_name=True, translate_name=True))
    # 원본은 그대로 두고 번역 이름의 사본을 만든다(자막은 사본 이름)
    assert media.exists() and (tmp_path / '그 방송.wav').read_bytes() == media.read_bytes()
    assert result.source == tmp_path / '그 방송.wav' and result.renamed_from == media
    assert [path.name for path in result.outputs + result.translated_outputs] == ['그 방송.en.srt', '그 방송.srt']


def test_names_already_in_the_target_language_or_untranslatable_stay(tmp_path, fake_engine):
    from services.tools.subtitles import Options, Translate
    korean, code = _wav(tmp_path / '오늘의 방송.wav'), _wav(tmp_path / 'clip.wav')
    translator = NamingTranslator({})                    # 'clip'은 옮기지 못한다
    service = _service(tmp_path, fake_engine, translator)
    job = Translate(target='한국어', model='m:1', main_name=True, translate_name=True)
    first = service.make(korean, Options(model='large-v3-turbo'), translate=job)
    second = service.make(code, Options(model='large-v3-turbo'), translate=job)
    assert translator.asked == ['clip.wav']              # 이미 한국어인 이름은 묻지도 않는다
    assert first.renamed_from is None and second.renamed_from is None
    assert korean.exists() and code.exists() and (tmp_path / 'clip.srt').exists()


def test_a_subtitle_next_to_its_video_is_not_taken_for_a_script(tmp_path):
    from services.tools.subtitles import match_scripts
    (tmp_path / 'a.wav').write_bytes(b''); (tmp_path / 'b.wav').write_bytes(b'')
    (tmp_path / 'a.srt').write_text('x', encoding='utf-8')               # a의 기존 자막
    (tmp_path / 'b.srt').write_text('x', encoding='utf-8'); (tmp_path / 'b.txt').write_text('x', encoding='utf-8')
    found = match_scripts([tmp_path / 'a.wav', tmp_path / 'b.wav'], tmp_path, tmp_path)
    assert found == {tmp_path / 'a.wav': None, tmp_path / 'b.wav': tmp_path / 'b.txt'}


# ── 쉼표마다 잘린 조각 큐 ──
def _paused(text, pause=800, comma_only=True):
    """쉼표 뒤마다 pause만큼 쉬는 낭독(한국어 낱말 하나 = 글자당 150ms)."""
    words, t = [], 0
    for word in text.split():
        words.append(Word(t, t + len(word) * 150, ' ' + word))
        t += len(word) * 150 + (pause if word.endswith(',') else 120)
    return words


LINE = '그래서 우리는, 아침 일찍, 역 앞에서 만나기로 했고, 그 다음에 같이 시장에 가서, 점심을 먹기로 했다.'


def test_pauses_after_commas_no_longer_cut_cues_into_two_word_fragments():
    rules = rules_for('ko')
    cues = build_cues(_paused(LINE), rules)
    assert [cue.lines for cue in cues] == [('그래서 우리는, 아침 일찍,', '역 앞에서 만나기로 했고,'),
                                           ('그 다음에 같이 시장에 가서,', '점심을 먹기로 했다.')]
    assert validate(cues, rules).ok and all(cue.end - cue.start >= 4000 for cue in cues)


def test_a_script_broken_at_every_comma_is_merged_but_sentences_stay_apart():
    rules = rules_for('ko')
    script = LINE.replace(', ', ',\n') + '\n다음 날은 비가 왔다.'
    words = _paused(LINE + ' 다음 날은 비가 왔다.')
    placed = align(script, words)
    cues = build_cues(placed.words, rules, boundaries=placed.boundaries)
    assert len(cues) == 3 and cues[-1].text == '다음 날은 비가 왔다.'      # 문장이 끝난 줄은 새 큐


def test_long_pauses_and_overfull_cues_are_not_merged():
    rules = rules_for('ko')
    apart = build_cues(_paused('오늘은 여기까지, 내일 또 만나요.', pause=2500), rules)
    assert [cue.text for cue in apart] == ['오늘은 여기까지,', '내일 또 만나요.']     # 긴 쉼은 넘지 않는다
    long = '가나다라마바사아자차 카타파하가나다라, 마바사아자차카타파하 가나다라마바사아, 자차카타파하가나다라 마바사.'
    cues = build_cues(_paused(long, pause=300), rules)
    assert len(cues) >= 2 and validate(cues, rules).ok                          # 두 줄을 넘기면 합치지 않는다


# ── 인식이 놓친 줄을 무음이 아닌 말소리에 ──
def test_a_line_missed_after_a_long_silence_is_shown_when_it_is_spoken_not_during_the_silence():
    heard, end = _spoken('one two three four')
    later, _ = _spoken('seven eight nine ten', start=end + 9000)            # 9초 무음(음악) 뒤
    script = 'one two three four.\nfive six.\nseven eight nine ten.'
    spoken_at = (end + 7000, end + 8800)                                    # 'five six'를 실제로 말한 때(VAD)
    placed = align(script, heard + later, speech=[(0, end), spoken_at, (end + 9000, end + 10600)])
    five = placed.words[placed.line_starts[1]]
    assert spoken_at[0] <= five.start < spoken_at[1]
    # VAD가 없어도, 인식은 했지만 글이 틀린 단어가 그 자리에 있으면 그곳에 놓는다
    misheard = [Word(end + 7000, end + 7800, ' fife'), Word(end + 7900, end + 8800, ' sicks')]
    placed = align(script, heard + misheard + later)
    assert end + 6900 <= placed.words[placed.line_starts[1]].start < end + 8800


def test_mid_sentence_pauses_keep_the_subtitle_on_screen_but_sentence_ends_do_not():
    from core.tools.subtitles import Cue, retime
    rules = rules_for('ko')
    cues = retime([Cue(0, 2000, ('그래서 우리는 아침 일찍,',)), Cue(3200, 5000, ('역 앞에서 만났다.',)),
                   Cue(6200, 8000, ('다음 날은 비가 왔다.',))], rules)
    assert cues[0].end == 3200 - rules.gap_ms          # 쉼표 뒤 1.2초 쉼: 다음 자막까지 이어 보인다
    assert cues[1].end < 6200 - rules.gap_ms           # 문장이 끝나면 쉼 동안 비운다


@pytest.mark.parametrize('seed', [0, 1, 2])
def test_simulated_recognition_errors_leave_little_speech_without_subtitles(seed):
    """whisper처럼 틀리는 인식(건너뜀 7%·앞부분만 8%·글자 오류 10%·무음 환각·애드리브)으로 150줄을 맞춘다."""
    from script_simulation import evaluate
    uncovered, misplaced, lines = evaluate(seed)
    assert uncovered < 0.08 and misplaced <= 3
    heavy, misplaced, _ = evaluate(seed, err=0.35, p_drop=0.15, p_partial=0.15)   # 한자·가나 차이 같은 큰 불일치
    assert heavy < 0.11 and misplaced <= 5


def test_the_service_gives_the_vad_speech_regions_to_the_script_alignment(tmp_path, fake_engine, monkeypatch):
    from core.tools import script_align
    from services.tools.subtitles import Options
    monkeypatch.setenv('FAKE_VAD_LOG', '1')
    fake_engine.vad_model().parent.mkdir(parents=True, exist_ok=True)
    fake_engine.vad_model().write_bytes(b'vad')
    seen = {}
    real = script_align.align

    def spy(text, words, **options):
        seen.update(options)
        return real(text, words, **options)

    monkeypatch.setattr(script_align, 'align', spy)
    script = tmp_path / 'script.txt'
    script.write_text('Hello and welcome to the show.\n', encoding='utf-8')
    _service(tmp_path, fake_engine).make(_wav(tmp_path / 'show.wav'),
                                         Options(model='large-v3-turbo', script=str(script)))
    assert seen['speech'] == ((500, 3000), (4000, 6000))           # 가짜 엔진이 알린 VAD 구간(원래 시간)


# ── 대본 줄을 못 찾은 구간만 대본 글을 힌트로 다시 듣기 ──
def _answer(sentences, step=300):
    """whisper-cli JSON 모양의 인식 결과(구간 안 시각)."""
    segments, t = [], 0
    for sentence in sentences:
        tokens = []
        for word in sentence.split():
            tokens.append({'text': ' ' + word, 'offsets': {'from': t, 'to': t + step - 30}, 'p': 0.9, 't_dtw': -1})
            t += step
        segments.append({'offsets': {'from': tokens[0]['offsets']['from'], 'to': t}, 'text': ' ' + sentence,
                         'tokens': tokens})
    return type('Transcript', (), {'data': {'result': {'language': 'en'}, 'transcription': segments}})()


def test_a_missed_line_is_listened_to_again_with_the_script_as_a_hint(tmp_path, fake_engine, monkeypatch):
    from services.tools.subtitles import Options, SubtitleService
    script = tmp_path / 'script.txt'
    script.write_text('MARY: Hello and welcome to the show.\nThe weather is nice today.\n'
                      'Today we talk about subtitles, and why rules matter.\n', encoding='utf-8')
    hints, calls = [], []
    original = SubtitleService._recognize_snippets

    def relisten(self, snippets, languages, model, options, work, report, cancelled, **kwargs):
        if work.name != 'relisten':                      # 일반 재확인은 그대로
            return original(self, snippets, languages, model, options, work, report, cancelled, **kwargs)
        hints.append(options.prompt)
        calls.append((len(snippets), model, kwargs.get('quality')))
        heard = ['Hello and welcome to the show.', 'The weather is nice today.',
                 'Today we talk about subtitles, and why rules matter.']
        return [_answer(heard if 'weather' in options.prompt else heard[:1] + heard[2:]) for _ in snippets]

    monkeypatch.setattr(SubtitleService, '_recognize_snippets', relisten)
    result = _service(tmp_path, fake_engine).make(_wav(tmp_path / 'show.wav'),
                                                  Options(model='large-v3-turbo', script=str(script)))
    assert hints and 'The weather is nice today.' in hints[0]          # 못 찾은 줄의 글을 힌트로
    # 처음 인식의 이름 힌트(Mary)는 다시 듣기 힌트에 넣지 않는다: 엔진이 600자에서 잘라 대본 줄이 잘린다
    assert not hints[0].startswith('Mary')
    # 구간을 묶어 한 번에 듣는다(모델을 구간마다 다시 올리지 않음). 사용자가 고른 모델·품질 그대로.
    assert len(calls) == 1 and calls[0][0] == len(result.relistened)
    assert calls[0][1] == 'large-v3-turbo' and calls[0][2] == 'best'
    assert result.relistened and result.relistened[0][2] is True       # 다시 들은 글이 더 가까워 반영
    assert result.script_missed == ()                                  # 이제 모든 줄을 음성에서 찾았다
    cues = {cue.text.replace('\n', ' '): cue for cue in result.cues}
    assert 'The weather is nice today.' in cues
    assert cues['The weather is nice today.'].end - cues['The weather is nice today.'].start >= 833


def test_relistening_that_does_not_help_changes_nothing(tmp_path, fake_engine, monkeypatch):
    from services.tools.subtitles import Options, SubtitleService
    script = tmp_path / 'script.txt'
    script.write_text('Hello and welcome to the show.\nThis line was cut in editing.\n'
                      'Today we talk about subtitles, and why rules matter.\n', encoding='utf-8')
    original = SubtitleService._recognize_snippets

    def relisten(self, snippets, languages, model, options, work, report, cancelled, **kwargs):
        if work.name != 'relisten':
            return original(self, snippets, languages, model, options, work, report, cancelled, **kwargs)
        return [_answer(['Hello and welcome to the show.', 'Today we talk about subtitles, and why rules matter.'])
                for _ in snippets]

    monkeypatch.setattr(SubtitleService, '_recognize_snippets', relisten)
    result = _service(tmp_path, fake_engine).make(_wav(tmp_path / 'show.wav'),
                                                  Options(model='large-v3-turbo', script=str(script)))
    assert result.relistened and result.relistened[0][2] is False and result.script_missed == (2,)
    # 빠른 품질은 다시 듣지 않는다
    fast = _service(tmp_path / 'f', fake_engine).make(_wav(tmp_path / 'show2.wav'),
                                                      Options(model='large-v3-turbo', script=str(script),
                                                              quality='fast'))
    assert fast.relistened == ()


def test_speech_that_is_not_in_the_script_is_filled_with_the_recognized_text():
    from core.tools.script_align import with_unscripted
    heard, end = _spoken('one two three four')
    adlib, end2 = _spoken('wow that was really great', start=end + 600)
    later, _ = _spoken('seven eight nine ten', start=end2 + 600)
    noise = [Word(end2 + 50, end2 + 300, ' uh', 0.3)]                   # 짧고 확신도 낮은 소리는 빼고
    placed = align('one two three four.\nseven eight nine ten.', heard + adlib + noise + later)
    assert [tuple(w.text.strip() for w in run) for run in placed.unscripted] == [
        ('wow', 'that', 'was', 'really', 'great')]
    words, boundaries, strict, spans = with_unscripted(placed)
    cues = build_cues(words, rules_for('en'), boundaries=boundaries, strict=strict)
    assert [cue.text for cue in cues] == ['one two three four.', 'wow that was really great',
                                          'seven eight nine ten.']
    assert spans == ((adlib[0].start, adlib[-1].end),)


def test_many_missed_ranges_are_heard_in_a_few_batches():
    """구간 수만큼 whisper를 띄우지 않는다: 힌트가 한 프롬프트에 드는 만큼 묶는다."""
    from core.tools import asr_review
    from services.tools.subtitles import RELISTEN_PROMPT_CHARS, relisten_batches
    ranges = [asr_review.Range(i * 10_000, i * 10_000 + 3000, 'script line not heard') for i in range(20)]
    wanted = [(item, 'line number %d of the script' % i) for i, item in enumerate(ranges)]
    batches = relisten_batches(ranges, wanted)
    assert [item for batch in batches for item, _lines in batch] == ranges          # 빠짐·순서 바뀜 없음
    assert len(batches) <= 2 < len(ranges)                                          # 20곳 → 두 번
    assert all(len(' '.join(' '.join(lines) for _i, lines in batch)) <= RELISTEN_PROMPT_CHARS for batch in batches)
    assert [lines for batch in batches for _i, lines in batch][3] == ['line number 3 of the script']


# ── 한 곳의 문제가 뒤 전체를 밀지 않는다 ──
def _read(lines, rng, start=0):
    words, truth, t = [], [], start
    for line in lines:
        t += 500
        s = t
        for raw in line.split():
            words.append(Word(t, t + len(raw) * 160, ' ' + raw, 0.9))
            t += len(raw) * 160 + 100
        truth.append((s, t))
    return words, truth, t


def _late_lines(placed, truth, first):
    starts = list(placed.line_starts) + [len(placed.words)]
    bad = 0
    for index in range(first, len(truth)):
        line = placed.words[starts[index]:starts[index + 1]]
        s, e = truth[index]
        bad += min(line[-1].end, e) - max(line[0].start, s) < 0.3 * (e - s)
    return bad


def test_an_hour_of_unscripted_speech_does_not_lose_the_rest_of_the_script():
    from script_simulation import make_script, SYL
    rng = random.Random(11)
    first, second = make_script(rng, 40), make_script(rng, 40)
    words, truth, end = _read(first, rng)
    t = end + 1000
    while t < end + 3_600_000:                                   # 대본에 없는 말 한 시간
        w = ''.join(rng.choice(SYL) for _ in range(rng.randint(1, 4)))
        words.append(Word(t, t + len(w) * 160, ' ' + w, 0.85)); t += len(w) * 160 + 120
    more, truth2, _ = _read(second, rng, t + 1000)
    placed = align('\n'.join(first + second), words + more)
    assert _late_lines(placed, truth + truth2, 40) == 0


def test_one_word_with_a_broken_end_time_does_not_push_everything_after_it():
    from core.tools import speech
    words = [Word(i * 400, i * 400 + 350, ' w%d' % i) for i in range(300)]
    words[100] = Word(words[100].start, words[100].end + 300_000, words[100].text)   # 끝이 5분 늦게 찍힘
    joined = speech.words_of([speech.Segment(0, 300_000, '', tuple(words), 0.9)])
    assert all(abs(a.start - b.start) < 500 for a, b in zip(joined[101:], words[101:]))


# ── 대본과 다르게 말한 곳·구분선·흐릿한 대본 밖 말 ──
def test_separator_and_title_lines_are_not_read_as_dialogue():
    from core.tools.script_align import parse_script
    text = ('제목: 봄날\n\n1화 오프닝\n\n안녕하세요.\n----------\n*** \n=== 2부 ===\n<봄날>\n'
            '--- 장면 전환\n\n반갑습니다.\n3장 남았어?\n1부터 다시 하자.\n…\n잘 가.')
    parsed = parse_script(text)
    assert [line.text for line in parsed if not line.aside] == [
        '안녕하세요.', '반갑습니다.', '3장 남았어?', '1부터 다시 하자.', '잘 가.']
    assert [line.text for line in parsed if line.aside] == [
        '제목: 봄날', '1화 오프닝', '=== 2부 ===', '<봄날>', '--- 장면 전환']
    srt = '1\n00:00:01,000 --> 00:00:02,000\n-----\n\n2\n00:00:03,000 --> 00:00:04,000\n다음\n'
    assert script_lines(srt) == ['다음']
    # 구분선은 자막에 나오지 않는다(예전에는 비교할 글자가 없어 '찾음'으로 보고 그대로 띄웠다)
    heard = [Word(0, 500, ' 안녕하세요'), Word(3000, 3500, ' 반갑습니다')]
    assert align('안녕하세요.\n----------\n반갑습니다.', heard).lines == ('안녕하세요.', '반갑습니다.')


def test_a_title_line_that_is_read_aloud_stays():
    heard, end = _spoken('일화 오프닝 안녕하세요 여러분')
    heard = [Word(0, 300, ' 1화'), Word(400, 800, ' 오프닝')] + _spoken('안녕하세요 여러분', start=900)[0]
    placed = align('1화 오프닝\n안녕하세요 여러분.', heard)
    assert placed.lines == ('1화 오프닝', '안녕하세요 여러분.') and placed.asides == ()


def _clear(text, start, prob=0.9, step=400):
    words, t = [], start
    for word in text.split():
        words.append(Word(t, t + step - 50, ' ' + word, prob))
        t += step
    return words, t


def test_speech_said_differently_from_the_script_is_shown_instead_of_unheard_script_lines():
    """대본 여섯 줄이 들리지 않고 그 자리에서 다른 말을 또렷하게 했다: 대본 글이 실제 말을 덮지 않는다."""
    from core.tools.script_align import with_unscripted
    first, end = _clear('안녕하세요 반갑습니다', 0)
    other, end2 = _clear(' '.join('전혀다른말%d' % i for i in range(20)), end + 1000)
    last, end3 = _clear('다음 장면입니다', end2 + 1000)
    script = '\n'.join(['안녕하세요 반갑습니다.'] + ['대본 문장 %d.' % i for i in range(6)] + ['다음 장면입니다.'])
    vad = [(0, end), (end + 1000, end2), (end2 + 1000, end3)]
    placed = align(script, first + other + last, speech=vad)
    assert placed.lines == ('안녕하세요 반갑습니다.', '다음 장면입니다.') and placed.missed == ()
    assert placed.replaced == tuple('대본 문장 %d.' % i for i in range(6))
    assert sum(len(run) for run in placed.unscripted) == 20               # 실제 말은 모두 자막에
    words, boundaries, strict, _spans = with_unscripted(placed)
    cues = build_cues(words, rules_for('ko'), boundaries=boundaries, strict=strict)
    assert all('대본 문장' not in cue.text for cue in cues)
    # 말소리 구간을 모르면 예전처럼 대본 글을 놓는다(근거가 모자라면 바꾸지 않는다)
    assert len(align(script, first + other + last).missed) == 6
    # 다시 듣기에서 다시 들을 곳을 고를 때도 예전처럼
    assert len(align(script, first + other + last, speech=vad, said_otherwise=False).missed) == 6


def test_a_line_whisper_skipped_keeps_the_script_text_in_the_speech_without_recognition():
    """그 자리 말소리(VAD)에 인식 글이 없으면 whisper가 건너뛴 것: 대본 글을 그 말소리에 놓는다."""
    first, end = _clear('안녕하세요 반갑습니다', 0)
    last, end2 = _clear('다음 장면입니다', end + 4000)
    skipped = (end + 500, end + 3500)                                       # 말했지만 인식이 건너뜀
    placed = align('안녕하세요 반갑습니다.\n오늘은 날씨가 좋네요.\n다음 장면입니다.', first + last,
                   speech=[(0, end), skipped, (end + 4000, end2)])
    assert placed.replaced == () and placed.missed == (2,)
    line = placed.words[placed.line_starts[1]]
    assert skipped[0] <= line.start < skipped[1]


def test_a_misheard_line_keeps_the_script_text():
    """대본 글자가 조금이라도 들렸으면 인식이 틀린 것으로 보고 대본을 지킨다."""
    first, end = _clear('one two three four', 0)
    misheard, end2 = _clear('fife sicks', end + 500)
    last, end3 = _clear('seven eight nine ten', end2 + 500)
    placed = align('one two three four.\nfive six.\nseven eight nine ten.', first + misheard + last,
                   speech=[(0, end3)])
    assert placed.replaced == () and placed.lines[1] == 'five six.'


def test_quiet_unscripted_speech_inside_voice_activity_is_kept():
    """배경음·작은 목소리처럼 확신도가 낮은 대본 밖 말: 말소리(VAD) 안이면 남기고, 밖(무음 환각)이면 뺀다."""
    first, end = _clear('안녕하세요 반갑습니다', 0)
    quiet, end2 = _clear(' '.join('작은소리%d' % i for i in range(10)), end + 1000, prob=0.45)
    last, end3 = _clear('다음 장면입니다', end2 + 1000)
    script = '안녕하세요 반갑습니다.\n다음 장면입니다.'
    inside = align(script, first + quiet + last, speech=[(0, end), (end + 1000, end2), (end2 + 1000, end3)])
    assert sum(len(run) for run in inside.unscripted) == 10
    outside = align(script, first + quiet + last, speech=[(0, end), (end2 + 1000, end3)])
    assert outside.unscripted == ()
    noise = [Word(end + 1000 + i * 400, end + 1350 + i * 400, ' 잡음%d' % i, 0.2) for i in range(10)]
    assert align(script, first + noise + last, speech=[(0, end3)]).unscripted == ()
