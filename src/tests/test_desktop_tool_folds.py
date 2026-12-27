"""번역·자막 화면: 구획 접기와 기억, 대본으로 시간 맞추기.

화면이 길어 실행 단추·진행률 아래 구획을 한꺼번에 볼 수 없었다. 구획마다 접을 수 있고, 접은 상태는
다음에 열 때 그대로다. 실행 단추와 진행률은 스크롤 영역 밖(위)에 있어 접어도 늘 보인다.
"""
import pytest

pytest.importorskip('tkinter')

from test_desktop_ui import pump, ui  # noqa: F401  (pytest fixture)
from test_subtitles import FakeTranslator, _wav, fake_engine  # noqa: F401  (pytest fixture)


def _open_translation(w):
    w.services.translator.local_models = lambda: ['gemma4:12b']
    w.navigate('tools'); w.open_tool('translate')
    pump(w, lambda: w.translation_model.get() == 'gemma4:12b', timeout=5)


def test_translation_sections_fold_and_the_choice_is_remembered(ui):
    w, svc, _ = ui
    _open_translation(w)
    folds = w.translation_folds
    assert set(folds.sections) == {'source', 'setup', 'models', 'options', 'glossary', 'preview'}
    preview = folds.sections['preview']
    assert preview.expanded and preview.body.winfo_ismapped()
    preview.button.invoke(); pump(w)
    assert not preview.expanded and not preview.body.winfo_ismapped()
    assert preview.frame.winfo_ismapped() and preview.button.cget('text').startswith('▶')   # 제목은 남는다
    assert w.translation_start_button.winfo_ismapped()          # 실행 단추는 접어도 보인다
    pump(w, lambda: svc.settings.translation_preferences().get('folded') == 'preview', timeout=4)
    # 다시 열면(새 창) 접은 상태 그대로
    preview.set_expanded(True, notify=False)
    w._translation_prefs_loaded = False
    w.translation_opened(); pump(w, lambda: not preview.expanded, timeout=4)


def test_translation_reads_as_numbered_steps_with_the_choices_in_their_headings(ui, tmp_path):
    w, svc, _ = ui
    _open_translation(w)
    steps = w.translation_folds.sections
    order = steps['source'].frame.master.pack_slaves()
    assert [order.index(steps[key].frame) for key in ('source', 'setup', 'options', 'preview')] == [0, 1, 2, 3]
    assert [str(steps[key].head.winfo_children()[0].cget('text')) for key in ('source', 'setup', 'options')] == [
        '1', '2', '3']
    hint = lambda key: str(steps[key]._hint.cget('text'))
    assert hint('source') == '번역할 파일이나 폴더를 고르세요'
    assert hint('setup') == '자동 감지 → 한국어 · gemma4:12b'
    assert hint('options') == '기본값 그대로 써도 됩니다' and not steps['options'].expanded
    w.translation_path.set(str(tmp_path / 'story.txt')); w.translation_precise.set(True)
    assert hint('source') == 'story.txt' and hint('options') == '바꾼 항목 1개: 정밀 모드 (느림)'
    # 세부 옵션을 펼친 상태는 '접은 구획'과 따로 저장되고, 다시 열면 그대로다
    steps['options'].button.invoke(); pump(w)
    pump(w, lambda: svc.settings.translation_preferences().get('advanced') is True, timeout=4)
    assert 'options' not in svc.settings.translation_preferences().get('folded', '')
    steps['options'].set_expanded(False, notify=False)
    w._translation_prefs_loaded = False
    w.translation_opened(); pump(w, lambda: steps['options'].expanded, timeout=4)


def test_an_option_explains_itself_only_when_asked(ui):
    import tkinter as tk
    from apps.shared.widgets import OptionList
    w, _, _ = ui
    parent = tk.Toplevel(w.root)
    value = tk.BooleanVar(master=parent, value=False)
    options = OptionList()
    options.add(options.group(parent), '예', value, '긴 설명')
    pump(w)
    row, label = parent.winfo_children()[0].winfo_children()[0].winfo_children()
    button = row.winfo_children()[1]
    assert not label.winfo_ismapped()
    button.invoke(); pump(w, label.winfo_ismapped)
    button.invoke(); pump(w, lambda: not label.winfo_ismapped())
    assert options.enabled_text() == '하지 않음'
    value.set(True)
    assert options.enabled_text() == '예' and options.changed_text() == '바꾼 항목 1개: 예'
    parent.destroy()


def test_subtitle_sections_fold_and_are_remembered(ui, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    folds = w.subtitle_folds
    assert set(folds.sections) == {'start', 'source', 'script', 'check', 'translate', 'models', 'rules', 'hint',
                                   'preview'}
    assert folds.sections['script'].expanded and folds.sections['check'].expanded
    folds.sections['translate'].toggle(); pump(w)
    pump(w, lambda: svc.settings.subtitle_preferences().get('folded', '') == 'translate', timeout=4)


def test_a_chosen_script_reaches_the_subtitle_service(ui, tmp_path, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    svc.subtitles.translator = FakeTranslator()
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    media = _wav(tmp_path / 'scene.wav')
    script = tmp_path / 'scene.txt'
    script.write_text('Hello and welcome to the show.\nToday we talk about subtitles.\nAnd why rules matter.\n',
                      encoding='utf-8')
    w.subtitle_path.set(str(media)); w.analyze_subtitle_input()
    pump(w, lambda: str(w.subtitle_start_button['state']) == 'normal')
    w.subtitle_script.set(str(script))
    w.start_subtitles()
    pump(w, lambda: not w.runner.busy('tools.subtitles') and (tmp_path / 'scene.srt').exists(), timeout=15)
    pump(w, lambda: '대본: scene.txt' in w.subtitle_report_text.get('1.0', 'end'), timeout=5)
    text = (tmp_path / 'scene.srt').read_text(encoding='utf-8-sig')
    assert 'Today we talk about subtitles.' in text and 'And why rules matter.' in text


def test_a_script_with_several_files_is_refused_before_starting(ui, tmp_path, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    w._subtitle_files = [_wav(tmp_path / 'a.wav'), _wav(tmp_path / 'b.wav')]
    script = tmp_path / 's.txt'; script.write_text('a\n', encoding='utf-8')
    w.subtitle_script.set(str(script))
    w.start_subtitles(); pump(w)
    assert '하나에만' in w.subtitle_status.get() and not w.runner.busy('tools.subtitles')


def test_a_script_folder_works_with_a_media_folder(ui, tmp_path, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    media = tmp_path / 'media'; media.mkdir()
    _wav(media / 'ep1.wav'); _wav(media / 'ep2.wav')
    scripts = tmp_path / 'scripts'; scripts.mkdir()
    (scripts / 'ep1.txt').write_text('Hello and welcome to the show.\n', encoding='utf-8')
    w.subtitle_path.set(str(media)); w.analyze_subtitle_input()
    pump(w, lambda: str(w.subtitle_start_button['state']) == 'normal')
    w.subtitle_script.set(str(scripts))
    assert '대본 사용' in w.subtitle_destination.cget('text')
    w.start_subtitles()
    pump(w, lambda: not w.runner.busy('tools.subtitles') and (media / 'ep1.srt').exists(), timeout=15)
    pump(w, lambda: '대본이 없어 건너뛴 파일 (1)' in w.subtitle_report_text.get('1.0', 'end'), timeout=5)
    assert not (media / 'ep2.srt').exists()


def test_the_name_option_is_remembered(ui, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    w.subtitle_translate_name.set(True)
    pump(w, lambda: svc.settings.subtitle_preferences().get('translate_name') is True, timeout=4)


def _answers(monkeypatch, *folders):
    """폴더 선택 창에 차례로 답한다."""
    from apps.shared import subtitle_controller
    queue = [str(folder) for folder in folders]
    monkeypatch.setattr(subtitle_controller.filedialog, 'askdirectory', lambda **_kw: queue.pop(0) if queue else '')
    return queue


def test_a_folder_with_scripts_and_videos_is_ready_at_once(ui, tmp_path, fake_engine, monkeypatch):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    home = tmp_path / 'season'; home.mkdir()
    _wav(home / 'ep1.wav'); _wav(home / 'ep2.wav')
    (home / 'ep1.txt').write_text('Hello and welcome to the show.\n', encoding='utf-8')
    (home / 'ep2.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nold\n', encoding='utf-8')  # 자막이지 대본 아님
    _answers(monkeypatch, home)
    w.choose_subtitle_script_home()
    pump(w, lambda: str(w.subtitle_start_button['state']) == 'normal', timeout=5)
    assert w.subtitle_script.get() == str(home) and w.subtitle_path.get() == str(home)
    assert sorted(path.name for path in w._subtitle_files) == ['ep1.wav', 'ep2.wav']
    assert '짝지은 영상·음성 1개 / 2개' in w.subtitle_script_summary.cget('text')


def test_without_videos_in_the_script_folder_the_media_folder_is_asked_for(ui, tmp_path, fake_engine, monkeypatch):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    scripts, media = tmp_path / 'scripts', tmp_path / 'media'
    scripts.mkdir(); media.mkdir()
    (scripts / 'ep1.txt').write_text('Hello.\n', encoding='utf-8')
    _wav(media / 'ep1.wav')
    left = _answers(monkeypatch, scripts, media)
    w.choose_subtitle_script_home()
    pump(w, lambda: w.subtitle_path.get() == str(media) and w._subtitle_files, timeout=5)
    assert not left and w.subtitle_script.get() == str(scripts)
    pump(w, lambda: '짝지은 영상·음성 1개 / 1개' in w.subtitle_script_summary.cget('text'), timeout=5)


def test_media_and_script_sections_sit_side_by_side_and_stack_when_narrow(ui, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.root.wm_geometry('1300x900')
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    w.choose_subtitle_source_kind('script')
    source, script = (w.subtitle_folds.sections[key].frame for key in ('source', 'script'))
    pump(w, lambda: source.winfo_width() > 1 and source.winfo_y() == script.winfo_y(), timeout=5)
    assert source.winfo_x() + source.winfo_width() <= script.winfo_x()        # 겹치지 않고 좌우로
    assert abs(source.winfo_width() - script.winfo_width()) <= 2              # 반씩
    w.root.wm_geometry('900x900')
    pump(w, lambda: script.winfo_y() > source.winfo_y() + source.winfo_height() - 2, timeout=5)  # 위아래로


def test_the_chosen_way_is_shown_on_its_own_button(ui, tmp_path, fake_engine, monkeypatch):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    styles = lambda: {key: str(button.cget('style')) for key, button in w.subtitle_mode_buttons.items()}
    assert styles() == {'home': 'Mode.TButton', 'split': 'Mode.TButton', 'file': 'TButton'}
    assert '아직 고르지 않았습니다' in w.subtitle_mode_label.cget('text')
    home = tmp_path / 'season'; home.mkdir()
    _wav(home / 'ep1.wav'); (home / 'ep1.txt').write_text('Hello.\n', encoding='utf-8')
    _answers(monkeypatch, home)
    w.choose_subtitle_script_home()
    pump(w, lambda: styles()['home'] == 'Mode.Selected.TButton', timeout=5)
    assert styles()['split'] == 'Mode.TButton' and '한 폴더' in w.subtitle_mode_label.cget('text')
    other = tmp_path / 'scripts'; other.mkdir()
    w.subtitle_script.set(str(other)); pump(w)                  # 대본 폴더만 다른 곳 → ②
    assert styles()['split'] == 'Mode.Selected.TButton' and styles()['home'] == 'Mode.TButton'
    assert '따로' in w.subtitle_mode_label.cget('text')
    one = tmp_path / 'one.txt'; one.write_text('Hello.\n', encoding='utf-8')
    w.subtitle_script.set(str(one)); pump(w)
    assert styles()['file'] == 'Accent.TButton' and '파일 하나' in w.subtitle_mode_label.cget('text')


def test_an_existing_subtitle_is_resynced_and_reviewed_from_the_screen(ui, tmp_path, fake_engine):
    from core.tools.subtitles import Cue, parse, to_srt
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    _wav(tmp_path / 'show.wav')
    path = tmp_path / 'show.en.srt'
    path.write_text(to_srt([Cue(5000, 6980, ('Hello and welcome to the show.',)),
                            Cue(6980, 9950, ('Today we talk about subtitles, and why rules matter.',))]),
                    encoding='utf-8')
    w.subtitle_mode.set('review'); pump(w)
    assert w.subtitle_start_button.cget('text') == '검수 시작'
    assert str(w.subtitle_mode_switch['review'].cget('style')) == 'Mode.Selected.TButton'
    w.subtitle_path.set(str(path)); w.analyze_subtitle_input()
    pump(w, lambda: str(w.subtitle_start_button['state']) == 'normal')
    assert '이름이 같은 영상·음성 1개' in w.subtitle_status.get()
    w.start_subtitles()
    pump(w, lambda: not w.runner.busy('tools.subtitles') and (tmp_path / 'show.en.og.srt').exists(), timeout=15)
    pump(w, lambda: '싱크 다시 맞추기' in w.subtitle_report_text.get('1.0', 'end'), timeout=5)
    assert parse(path.read_text(encoding='utf-8-sig'))[0].start <= 200


def test_review_only_runs_without_a_media_file(ui, tmp_path, fake_engine):
    from core.tools.subtitles import Cue, parse, to_srt
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    path = tmp_path / 'notes.srt'
    path.write_text(to_srt([Cue(0, 1200, ('So we went',)), Cue(1300, 2600, ('to the market.',))]), encoding='utf-8')
    w.subtitle_mode.set('review'); w.subtitle_resync_sync.set(False)
    w.subtitle_path.set(str(path)); w.analyze_subtitle_input()
    pump(w, lambda: str(w.subtitle_start_button['state']) == 'normal')
    w.start_subtitles()
    pump(w, lambda: not w.runner.busy('tools.subtitles') and '검수 교정' in w.subtitle_report_text.get('1.0', 'end'),
         timeout=10)
    assert parse(path.read_text(encoding='utf-8-sig'))[0].text == 'So we went to the market.'
    assert '앞 자막과 합침' in w.subtitle_report_text.get('1.0', 'end')


def test_a_folder_of_existing_subtitles_is_reviewed_then_translated_from_the_screen(ui, tmp_path, fake_engine):
    from core.tools.subtitles import Cue, to_srt
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    svc.subtitles.translator = FakeTranslator()
    svc.translator.local_models = lambda: ['gemma4:12b']
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    folder = tmp_path / 'docs'; (folder / 'part').mkdir(parents=True)
    for name in ('a.srt', 'part/b.srt'):
        (folder / name).write_text(to_srt([Cue(0, 1200, ('So we went',)), Cue(1300, 2600, ('to the market.',))]),
                                   encoding='utf-8')
    w.subtitle_mode.set('review'); w.subtitle_resync_sync.set(False)
    w.subtitle_translate.set(True)
    w.subtitle_path.set(str(folder)); w.analyze_subtitle_input()
    pump(w, lambda: w.subtitle_llm.get() == 'gemma4:12b' and str(w.subtitle_start_button['state']) == 'normal',
         timeout=5)
    assert '"docs.ko"' in w.subtitle_destination.cget('text')
    w.start_subtitles()
    out = tmp_path / 'docs.ko'
    pump(w, lambda: not w.runner.busy('tools.subtitles') and (out / 'part' / 'b.srt').exists(), timeout=15)
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob('*.srt')) == ['a.srt', 'part/b.srt']
    assert {'a.en.srt', 'a.srt'} <= {p.name for p in out.iterdir()}
    pump(w, lambda: '결과 폴더' in w.subtitle_report_text.get('1.0', 'end'), timeout=5)


def test_the_chosen_mode_is_remembered(ui, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    w.subtitle_mode.set('review')
    pump(w, lambda: svc.settings.subtitle_preferences().get('mode') == 'review', timeout=4)


def test_a_folder_with_translation_goes_to_a_result_folder_from_the_screen(ui, tmp_path, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    svc.subtitles.translator = FakeTranslator()
    svc.translator.local_models = lambda: ['gemma4:12b']
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    folder = tmp_path / 'show'; folder.mkdir()
    _wav(folder / 'ep1.wav')
    w.subtitle_path.set(str(folder)); w.analyze_subtitle_input()
    w.subtitle_translate.set(True)
    pump(w, lambda: w.subtitle_llm.get() == 'gemma4:12b' and str(w.subtitle_start_button['state']) == 'normal',
         timeout=5)
    assert '"show.ko"' in w.subtitle_destination.cget('text') and '원본 폴더는 그대로' in w.subtitle_destination.cget('text')
    w.start_subtitles()
    out = tmp_path / 'show.ko'
    pump(w, lambda: not w.runner.busy('tools.subtitles') and (out / 'ep1.wav').exists(), timeout=15)
    assert sorted(p.name for p in folder.iterdir()) == ['ep1.wav']            # 원본 폴더에는 아무것도 생기지 않는다
    assert {'ep1.srt', 'ep1.en.srt', 'ep1.wav'} <= {p.name for p in out.iterdir()}
    pump(w, lambda: '결과 폴더' in w.subtitle_report_text.get('1.0', 'end'), timeout=5)


def test_step_one_offers_three_starting_points_and_shows_only_what_each_needs(ui, fake_engine):
    """1단계 자막 원본은 셋 중 하나를 고르는 것이다. 고른 것에 맞는 구획과 2단계 검수 선택지만 보인다."""
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.root.wm_geometry('1300x900')
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    styles = lambda: {key: str(button.cget('style')) for key, button in w.subtitle_mode_switch.items()}
    script = w.subtitle_folds.sections['script'].frame
    assert [str(w.subtitle_folds.sections[key].head.winfo_children()[0].cget('text'))
            for key in ('start', 'check', 'translate')] == ['1', '2', '3']
    assert w.subtitle_source_kind() == 'make' and styles()['make'] == 'Mode.Selected.TButton'
    pump(w); assert not script.winfo_ismapped()                              # 대본 구획은 숨는다
    assert w.subtitle_check_make.winfo_ismapped() and not w.subtitle_check_review.winfo_ismapped()

    w.choose_subtitle_source_kind('script'); pump(w, lambda: script.winfo_ismapped(), timeout=5)
    assert styles() == {'make': 'Mode.TButton', 'script': 'Mode.Selected.TButton', 'review': 'Mode.TButton'}
    assert w.subtitle_mode.get() == 'make' and '대본 그대로' in w.subtitle_kind_hint.cget('text')

    w.choose_subtitle_source_kind('review'); pump(w)
    assert styles()['review'] == 'Mode.Selected.TButton' and w.subtitle_start_button.cget('text') == '검수 시작'
    assert not script.winfo_ismapped()
    assert w.subtitle_check_review.winfo_ismapped() and not w.subtitle_check_make.winfo_ismapped()
    assert '다듬을 자막' in w.subtitle_status.get()


def test_choosing_audio_only_drops_a_picked_script_and_typing_one_switches_back(ui, tmp_path, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    one = tmp_path / 'one.txt'; one.write_text('Hello.\n', encoding='utf-8')
    w.subtitle_script.set(str(one)); pump(w)
    assert w.subtitle_source_kind() == 'script'                             # 대본을 넣으면 따라간다
    w.choose_subtitle_source_kind('make'); pump(w)
    assert w.subtitle_script.get() == '' and w.subtitle_source_kind() == 'make'   # 숨긴 대본이 몰래 쓰이지 않는다


def test_script_mode_without_a_script_asks_for_one(ui, tmp_path, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    media = _wav(tmp_path / 'scene.wav')
    w.choose_subtitle_source_kind('script')
    w.subtitle_path.set(str(media)); w.analyze_subtitle_input()
    pump(w, lambda: str(w.subtitle_start_button['state']) == 'normal')
    w.start_subtitles(); pump(w)
    assert '대본 파일이나 폴더를 먼저 고르세요' in w.subtitle_status.get()
    assert not w.runner.busy('tools.subtitles') and not (tmp_path / 'scene.srt').exists()


def test_a_file_that_is_not_media_is_not_called_ready(ui, tmp_path, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    note = tmp_path / 'note.pdf'
    note.write_bytes(b'%PDF')
    w.subtitle_path.set(str(note)); w.analyze_subtitle_input()
    pump(w, lambda: not w.runner.busy('tools.subtitles.inspect'), timeout=5); pump(w)
    assert '지원하지 않는 형식' in w.subtitle_status.get()
    assert str(w.subtitle_start_button['state']) == 'disabled'
