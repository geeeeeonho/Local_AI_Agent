"""대본 맞추기에 번역의 대본 판정을 쓴다: 말하지 않는 글(장면 제목·인물 이름·지문·화자 이름표)은 음성에서
들리지 않을 때만 자막에서 빼고, 다음 줄로 이어지는 문장은 새 큐를 강제하지 않는다.
"""
from core.tools.script_align import align, parse_script, script_lines, with_unscripted
from core.tools.subtitles import Word, build_cues, rules_for
from test_subtitles import fake_engine  # noqa: F401  (pytest fixture)

SCREENPLAY = """Title: BRICK & STEEL
Author: Someone

EXT. BRICK'S PATIO - DAY

A gorgeous day. The sun is shining. Brick sits quietly,
contemplating something.

STEEL
Beer's ready!

BRICK
Are they cold?

Steel sits. They laugh at the dumb joke.

STEEL
(beer raised)
To *retirement*.

BRICK ^
To retirement.

SMASH CUT TO:

.FLASHBACK

DAN (V.O.)
Then let's retire them.
Permanently.
"""
SPOKEN = "Beer's ready are they cold to retirement to retirement then let's retire them permanently"


def _spoken(text, start=0, step=400):
    words, t = [], start
    for word in text.split():
        words.append(Word(t, t + step - 50, ' ' + word))
        t += step
    return words


def _chars(text, start=0, step=300):
    return [Word(start + i * step, start + i * step + step - 30, char) for i, char in enumerate(text)]


def _cues(placed, language='en'):
    words, boundaries, strict, _spans = with_unscripted(placed)
    return [cue.text.replace('\n', ' ') for cue in build_cues(words, rules_for(language), boundaries=boundaries,
                                                              strict=strict)]


def test_screenplay_keeps_only_dialogue_when_the_rest_is_not_heard():
    parsed = parse_script(SCREENPLAY)
    assert [line.text for line in parsed if not line.aside] == [
        "Beer's ready!", 'Are they cold?', 'To retirement.', 'To retirement.', "Then let's retire them.",
        'Permanently.']                       # 강조 표기 *…*도 뺀다
    placed = align(SCREENPLAY, _spoken(SPOKEN))
    assert placed.missed == ()                # 장면 제목·지문은 '음성에서 찾지 못한 줄'로 알리지 않는다
    assert _cues(placed) == ["Beer's ready!", 'Are they cold?', 'To retirement.', 'To retirement.',
                             "Then let's retire them.", 'Permanently.']
    assert 'SMASH CUT TO:' in placed.asides and 'STEEL' in placed.asides and 'Title: BRICK & STEEL' in placed.asides


def test_long_action_lines_do_not_hide_the_dialogue_between_them():
    action = ('The camera drifts over an endless parking lot while seagulls argue about french fries and nobody '
              'notices the old car humming in the corner of the frame. ') * 3
    lines = []
    for number in range(8):
        lines += [action, '', 'ALICE', 'Line number %s is spoken here.' % ('one two three four five six seven '
                                                                            'eight'.split()[number]), '']
    spoken = ' '.join('Line number %s is spoken here' % word for word in
                      'one two three four five six seven eight'.split())
    placed = align('\n'.join(lines), _spoken(spoken))
    assert placed.missed == () and len(placed.lines) == 8


def test_unheard_speaker_labels_are_dropped_but_heard_ones_stay():
    placed = align('BOB: Well, hello there.\nALICE: Hi Bob.\n', _spoken('well hello there hi bob'))
    assert placed.lines == ('Well, hello there.', 'Hi Bob.') and placed.unread_labels == 2
    assert _cues(placed) == ['Well, hello there.', 'Hi Bob.']
    # 'Remember:'처럼 이름표 모양이라도 실제로 말하면 자막에 남긴다
    placed = align('Remember: always check the stove.\n', _spoken('remember always check the stove'))
    assert placed.lines == ('Remember: always check the stove.',) and placed.unread_labels == 0


def test_a_heading_read_aloud_by_a_narrator_stays():
    placed = align('INT. KITCHEN - NIGHT\n\nShe opens the fridge.\n',
                   _spoken('interior kitchen night she opens the fridge'))
    assert placed.lines == ('INT. KITCHEN - NIGHT', 'She opens the fridge.') and placed.asides == ()


def test_korean_and_japanese_scripts_with_full_width_labels_and_scene_numbers():
    script = 'S#1. 부엌 / 밤\n\n철수: 너 어디 갔었어?\n영희：그냥 잠깐 나갔다 왔어.\n'
    placed = align(script, _spoken('너 어디 갔었어 그냥 잠깐 나갔다 왔어'))
    assert placed.lines == ('너 어디 갔었어?', '그냥 잠깐 나갔다 왔어.') and placed.asides == ('S#1. 부엌 / 밤',)
    placed = align('アリス：どこに行ってたの？\nボブ：ちょっと散歩。\n', _chars('どこに行ってたのちょっと散歩'), spaced=False)
    assert placed.lines == ('どこに行ってたの？', 'ちょっと散歩。') and placed.unread_labels == 2


def test_a_sentence_wrapped_over_two_lines_is_not_forced_into_two_cues():
    script = 'I told you we should have left\nbefore the storm hit, but you never listen.\nBOB: Fine.\n'
    parsed = parse_script(script)
    assert [line.continues for line in parsed] == [False, True, False]
    placed = align(script, _spoken('I told you we should have left before the storm hit but you never listen fine'))
    assert placed.continued == (1,) and placed.boundaries == (placed.line_starts[2],)
    cues = _cues(placed)
    assert cues[-1] == 'Fine.' and 'left before' in ' '.join(cues)      # 줄이 아니라 자막 규칙이 끊는다
    assert len(placed.line_starts) == 3       # 줄 단위 검토(못 찾은 줄·다시 듣기)는 그대로 줄마다


def test_lines_that_end_a_sentence_or_follow_a_blank_line_still_start_new_cues():
    parsed = parse_script('Hello there.\nhow are you\n\nand you\nI am fine.\n')
    # 끝맺음 뒤 소문자 시작은 이어지지 않고(문장이 끝났다), 빈 줄 너머로는 잇지 않는다.
    # 'and you' → 'I am fine.': 묶음 마지막 줄이 기호로 끝나므로 기호 없는 끝은 이어진다고 본다.
    assert [line.continues for line in parsed] == [False, False, False, True]
    subtitles = '1\n00:00:01,000 --> 00:00:02,000\nIf you go,\n\n2\n00:00:02,000 --> 00:00:03,000\nI go too.\n'
    assert [line.continues for line in parse_script(subtitles)] == [False, True]


def test_a_script_made_only_of_asides_is_used_as_written():
    placed = align('INT. HOUSE - DAY\n\nEXT. ROAD - NIGHT\n', _spoken('house day road'))
    assert placed.lines == ('INT. HOUSE - DAY', 'EXT. ROAD - NIGHT') and placed.asides == ()
    assert script_lines('BOB: Hi.\n') == ['BOB: Hi.']             # 줄 목록은 이름표를 포함한 원래 글


def test_the_subtitle_service_leaves_out_unspoken_screenplay_text_and_reports_it(tmp_path, fake_engine):
    from apps_report import report
    from services.tools.subtitles import Options
    from test_subtitles import _service, _wav
    from core.tools.subtitles import parse
    media = _wav(tmp_path / 'show.wav')
    script = tmp_path / 'show.txt'
    script.write_text('INT. STUDIO - DAY\n\nThe host walks in and waves at the audience.\n\nHOST\n'
                      'Hello, and WELCOME to the show!\n\nHOST (CONT\'D)\nToday we talk about subtitles,\n'
                      'and why rules matter.\n\nGUEST\nThis line is never said.\n\nFADE OUT.\n', encoding='utf-8')
    result = _service(tmp_path, fake_engine).make_many([media], Options(model='large-v3-turbo',
                                                                         script=str(script))).results[0][1]
    texts = [cue.text.replace('\n', ' ') for cue in parse(result.outputs[0].read_text(encoding='utf-8-sig'))]
    assert texts[0] == 'Hello, and WELCOME to the show!'
    assert not any(word in ' '.join(texts) for word in ('STUDIO', 'waves', 'HOST', 'FADE'))
    assert result.script_missed == (4,)       # 대사인데 안 들린 줄만 알린다
    assert 'FADE OUT.' in result.script_asides and 'HOST' in result.script_asides
    assert '음성에 없어 자막에서 뺌: 장면 제목·인물 이름 줄' in report(result)
