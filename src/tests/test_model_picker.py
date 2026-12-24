"""도구의 모델 선택: 분류표(단계·분류)와 예상 GPU 사용량."""
import pytest

from launcher.models import model_catalog as catalog
from services.models.advisor import estimate_for, load_state, projection

MID = 'hf.co/mradermacher/gemma-4-12B-it-abliterix-GGUF:Q6_K'
HIGH = 'gemma4:26b-a4b-it-qat'
GPU = {'total_gib': 16.0, 'free_gib': 14.0}


def state(need, *, gpu=GPU, loaded=False, mode='gpu'):
    estimate = {'need_gib': need, 'mode': mode}
    return load_state(projection(gpu, estimate, same_model_loaded=loaded), estimate)


def test_load_state_separates_busy_now_from_too_big_for_the_card():
    assert state(8.0) == 'fits'
    assert state(13.0) == 'busy'                  # 16 GiB 카드에는 되지만 지금 남은 양으로는 부족
    assert state(15.0) == 'over'
    assert state(None, mode='offload') == 'over'
    assert state(8.0, loaded=True) == 'loaded'
    assert state(8.0, gpu=None) == state(None) == 'unknown'


def test_estimate_lookup_ignores_case_and_falls_back_to_the_catalogue():
    snapshot = {'estimates': {MID: {'need_gib': 11.0, 'mode': 'gpu'}}}
    assert estimate_for(snapshot, MID.lower(), 9.8)['need_gib'] == 11.0
    assert estimate_for({}, MID, 9.8)['need_gib'] == 9.8


def test_level_ranges_are_written_from_the_level_table():
    assert [catalog.level_range(key) for key in catalog.LEVEL_KEYS] == ['13GB 초과', '7~13GB', '7GB 이하']


def test_guide_uses_the_same_classification_as_the_models_screen(tmp_path):
    from test_desktop_services import make
    svc, _ = make(tmp_path)
    guide = svc.models.choice_guide()
    mid = guide['models'][MID.casefold()]
    assert (mid['level_label'], mid['roles']) == ('중', ['무검열'])
    assert guide['models']['gemma4:12b']['roles'] == ['코딩', '검색·도구', '사무·문서 보조', '범용']
    assert guide['models']['bge-m3:567m']['roles'] == ['RAG 임베딩']
    assert set(guide['models']) == {tag.casefold() for tag in catalog.catalog_tags()}
    svc.close()


# ── 화면 ──
tkinter = pytest.importorskip('tkinter')
from test_desktop_ui import pump, ui  # noqa: E402,F401  (pytest fixture)


def guide(svc, **snapshot):
    values = svc.models.choice_guide()
    values['snapshot'] = {'gpu': GPU, 'loaded_known': True, 'loaded_tags': [], 'estimates': {
        MID: {'need_gib': 10.4, 'mode': 'gpu', 'source': 'gguf'},
        HIGH: {'need_gib': 17.6, 'mode': 'gpu', 'source': 'llmfit', 'tps': 12.4}}, **snapshot}
    return values


def open_translation(w, svc):
    chosen = guide(svc)
    svc.models.choice_guide = lambda: chosen
    svc.translator.local_models = lambda: ['bge-m3:567m', 'mine:latest', MID, HIGH]
    w.navigate('tools'); w.open_tool('translate')
    pump(w, lambda: w.translation_model_picker.guide and w.translation_model.get(), timeout=5)
    return w.translation_model_picker


def test_table_lists_models_by_level_with_their_gpu_share(ui):
    w, svc, _ = ui
    picker = open_translation(w, svc)
    assert list(picker.buttons) == [HIGH, MID, 'mine:latest', 'bge-m3:567m']
    rows = {row['name']: row for row in picker.rows}
    assert (rows[MID]['level'], rows[MID]['roles'], rows[MID]['gpu']) == ('중', '무검열', '10.4 GiB · 65%')
    assert rows[MID]['state'] == '여유 있음'
    assert rows[HIGH]['gpu'].endswith('110%')
    assert rows[HIGH]['state'] == 'GPU 초과 · 약 12토큰/초'
    assert [row['heading'] for row in picker.rows] == [
        '상 단계 · 13GB 초과', '중 단계 · 7~13GB', '분류표에 없는 모델', '번역에 쓰지 않는 모델']
    assert 'disabled' in picker.buttons['bge-m3:567m'].state()
    assert rows['bge-m3:567m']['state'] == '번역 불가'


def test_row_and_combobox_choose_the_same_model(ui):
    w, svc, _ = ui
    picker = open_translation(w, svc)
    picker.buttons[MID].invoke(); pump(w)
    assert w.translation_model.get() == MID == w.translation_model_box.get()
    assert '중 단계 · 무검열 · 예상 GPU 10.4 GiB · 65%' in picker.summary.cget('text')
    assert float(picker.bar['value']) == pytest.approx(65)
    w.translation_model.set(HIGH); pump(w)
    assert 'selected' in picker.buttons[HIGH].state() and 'selected' not in picker.buttons[MID].state()
    assert float(picker.bar['value']) == 100
    # 비교표는 접힌 채 시작하고 요약은 늘 보인다. 펼친 상태는 다음에 열 때도 그대로다.
    models = w.translation_folds.sections['models']
    assert not picker.table.winfo_ismapped() and picker.summary.winfo_ismapped()
    models.button.invoke(); pump(w, picker.table.winfo_ismapped)
    pump(w, lambda: svc.settings.translation_preferences().get('folded') == '+models', timeout=4)
    models.set_expanded(False, notify=False)
    w._translation_prefs_loaded = False
    w.translation_opened(); pump(w, lambda: models.expanded, timeout=4)


def test_names_stay_selectable_when_the_guide_cannot_be_read(ui):
    w, svc, _ = ui
    def broken(): raise RuntimeError('no guide')
    svc.models.choice_guide = broken
    svc.translator.local_models = lambda: [MID]
    w.navigate('tools'); w.open_tool('translate')
    pump(w, lambda: w.translation_model.get() == MID and not w.runner.busy('tools.models.guide'), timeout=5)
    assert list(w.translation_model_picker.buttons) == [MID]


def test_model_cards_show_their_share_of_the_gpu(ui):
    w, svc, _ = ui
    w.navigate('models'); w.model_tabs.select(w.model_pages['choose'])
    pump(w, lambda: bool(w.choice_vars) and not w.runner.busy('models.gpu.advisor'), timeout=5)
    w.show_gpu_advisor(guide(svc)['snapshot'])
    notes = lambda tag: {text.get() for _note, text in w.gpu_card_notes[tag]}
    assert notes(MID) == {'GPU 65% · 중간 추천 · Q6_K'}
    assert notes('gemma4:12b') == {'GPU 48% · 역할 공유'}
    w.show_gpu_advisor({'gpu': None})
    assert notes(MID) == {'중간 추천 · Q6_K'}
