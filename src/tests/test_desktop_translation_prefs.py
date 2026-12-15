"""번역·자막 도구 설정은 앱을 껐다 켜도 남아야 한다.

설정은 바꾼 뒤 0.8초를 모아 저장한다. 바꾸자마자 창을 닫으면 그 저장이 실행되기 전에 창이 닫혀 직전
설정이 사라졌다. 마우스(오른쪽 단추 메뉴)로 붙여 넣은 용어집도 키 입력이 없어 저장되지 않았고,
[용어 사전 수정]의 "고정 용어집에도 추가" 선택은 아예 저장 대상이 아니었다.
"""
import time

import pytest

pytest.importorskip('tkinter')

from test_desktop_ui import pump, ui  # noqa: F401  (pytest fixture)
from test_desktop_tool_folds import _open_translation
from test_subtitles import fake_engine  # noqa: F401  (pytest fixture)


def _close(w):
    w.request_close()
    deadline = time.monotonic() + 5
    while not w.closed and time.monotonic() < deadline:
        w.root.update(); time.sleep(.01)
    assert w.closed


def test_changes_made_just_before_closing_are_saved(ui):
    w, svc, _ = ui
    _open_translation(w)
    w.translation_precise.set(True)
    w.translation_kind.set('소설')
    w.translation_terms_editor.remember.set(False)
    w.translation_glossary_text.insert('1.0', '佐藤 = 사토')        # 붙여넣기처럼 키 입력 없이
    pump(w)
    assert w._deferred_saves                                         # 아직 0.8초가 지나지 않았다
    _close(w)
    prefs = svc.settings.translation_preferences()
    assert prefs['precise'] is True and prefs['kind'] == '소설'
    assert prefs['remember_terms'] is False
    assert prefs['glossary'] == '佐藤 = 사토'


def test_saved_choices_come_back_when_the_tool_opens_again(ui):
    w, svc, _ = ui
    svc.settings.set_translation_preferences({'precise': True, 'remember_terms': False, 'kind': '소설',
                                              'glossary': 'ねこ = 고양이'})
    _open_translation(w)
    pump(w, lambda: w.translation_precise.get(), timeout=4)
    assert w.translation_terms_editor.remember.get() is False
    assert w.translation_kind.get() == '소설'
    assert w.translation_glossary_text.get('1.0', 'end').strip() == 'ねこ = 고양이'


def test_subtitle_choices_made_just_before_closing_are_saved(ui, fake_engine):
    w, svc, _ = ui
    svc.subtitles.engine = fake_engine
    w.navigate('tools'); w.open_tool('subtitles')
    pump(w, lambda: w.subtitle_model.get() != '', timeout=5)
    pump(w, lambda: getattr(w, '_subtitle_loading', True) is False, timeout=4)
    w.subtitle_keep_sounds.set(True)
    w.subtitle_terms_editor.remember.set(False)
    w.subtitle_prompt_text.insert('1.0', '등장인물: 하린')
    pump(w)
    _close(w)
    prefs = svc.settings.subtitle_preferences()
    assert prefs['keep_sounds'] is True and prefs['remember_terms'] is False
    assert prefs['prompt'] == '등장인물: 하린'


def test_deferred_saves_collapse_into_one(ui):
    w, _, _ = ui
    calls = []
    for _ in range(3):
        w.defer_save('demo', lambda: calls.append(1), delay=50)
    pump(w, lambda: calls, timeout=2)
    pump(w)
    assert calls == [1] and not w._deferred_saves
