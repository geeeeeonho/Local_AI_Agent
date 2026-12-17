"""Finding and adjusting models, and moving between tools, without hunting.

The catalogue table holds about thirty cards; a search box and a view
("installed only" / "what applying changes") narrow it without rebuilding
anything. The Tools hub shows its cards side by side, and an open tool can
switch to another one from its title.
"""
import pytest

from apps.shared.model_groups import matches_filter, search_text

pytest.importorskip('tkinter')
from apps.shared.models_view import CATALOG_VIEWS, catalog_view_key  # noqa: E402

from test_desktop_models_screen import ui, open_models, pump, store_model  # noqa: F401


def packed_tags(w):
    return {tag for tag, cards in w.choice_cards.items()
            for card in cards if card.winfo_manager()}


def filter_now(w, text='', view='all'):
    w.catalog_filter_view.set(dict(CATALOG_VIEWS)[view])
    w.catalog_filter_text.set(text)
    w.apply_catalog_filter()
    pump(w)


# ── pure matching ───────────────────────────────────────────────────────
def test_every_search_word_must_match_case_insensitively():
    text = search_text({'tag': 'Qwen2.5-Coder:14b', 'desc': '코딩 안정', 'note': ''}, '코딩')
    assert matches_filter(text, 'qwen 14B', 'all', installed=False, selected=False)
    assert not matches_filter(text, 'qwen 7b', 'all', installed=False, selected=False)
    assert matches_filter(text, '', 'all', installed=False, selected=False)


def test_views_follow_disk_state_and_pending_change():
    assert matches_filter('x', '', 'installed', installed=True, selected=False)
    assert not matches_filter('x', '', 'installed', installed=False, selected=True)
    assert matches_filter('x', '', 'changes', installed=False, selected=True)
    assert matches_filter('x', '', 'changes', installed=True, selected=False)
    assert not matches_filter('x', '', 'changes', installed=True, selected=True)
    assert catalog_view_key('없는 보기') == 'all'


# ── model screen ────────────────────────────────────────────────────────
def test_gpu_side_panel_gets_its_width(ui):
    # Its content is packed; with only grid propagation off the panel asked
    # for its 1px canvas and the GPU bars were never visible.
    w, _, _ = ui
    w.root.wm_geometry('1600x950')
    open_models(w)
    pump(w)
    for _ in range(10):
        w.root.update()
    assert w.model_side_visible()
    bar = w.gpu_bars['used'][0]
    assert bar.winfo_ismapped() and bar.winfo_width() > 100


def test_gpu_panel_steps_aside_on_narrow_windows_until_asked(ui):
    w, _, _ = ui
    w.root.wm_geometry('900x600')
    open_models(w)
    for _ in range(10):
        w.root.update()
    assert not w.model_side_visible()
    assert '보기' in w.model_side_toggle_text.get()
    # A card's GPU button brings the panel back to show its answer.
    w.inspect_model(next(iter(w.choice_vars)))
    pump(w)
    assert w.model_side_visible()
    w.toggle_model_side()
    pump(w)
    assert not w.model_side_visible()
    w.toggle_model_side()
    pump(w)
    assert w.model_side_visible() and '숨기기' in w.model_side_toggle_text.get()


def test_search_narrows_cards_and_keeps_checkbox_choices(ui):
    w, _, _ = ui
    open_models(w)
    everything = packed_tags(w)
    target = next(tag for tag in w.choice_cards if 'coder' in tag)
    w.choice_vars[target].set(not w.choice_vars[target].get())
    chosen = w.choice_vars[target].get()
    filter_now(w, 'coder')
    shown = packed_tags(w)
    assert target in shown and shown < everything
    assert all('coder' in w._catalog_search[tag] for tag in shown)
    assert '개 표시' in w.catalog_filter_count.get()
    filter_now(w, '')
    assert packed_tags(w) == everything
    assert w.choice_vars[target].get() == chosen
    assert w.catalog_filter_count.get() == ''


def test_role_name_finds_that_roles_models(ui):
    w, _, _ = ui
    open_models(w)
    filter_now(w, '코딩')
    coding = w.catalog_groups['role:coding:tier:1'].frame
    assert coding.winfo_manager() == 'grid'
    assert packed_tags(w)


def test_no_match_hides_rows_and_says_so(ui):
    w, _, _ = ui
    open_models(w)
    filter_now(w, 'zz-no-such-model')
    assert packed_tags(w) == set()
    assert '없습니다' in w.catalog_filter_count.get()
    assert w.catalog_groups['role:coding:tier:1'].frame.winfo_manager() == ''
    filter_now(w, '')
    assert w.catalog_groups['role:coding:tier:1'].frame.winfo_manager() == 'grid'


def test_changes_view_shows_exactly_what_apply_would_touch(ui):
    w, svc, _ = ui
    open_models(w)
    filter_now(w, view='changes')
    plan = svc.models.plan_changes(w.selected_tags(), installed=w.catalog_installed())
    assert packed_tags(w) == set(plan['install']) | set(plan['remove'])


def test_installed_view_lists_only_models_on_disk(ui):
    w, svc, _ = ui
    open_models(w)
    filter_now(w, view='installed')
    assert packed_tags(w) <= w.catalog_installed()


def test_search_opens_options_with_matches_then_restores_fold(ui):
    w, _, _ = ui
    open_models(w)
    options = w.catalog_groups['role:coding:options']
    assert not options.expanded
    # A model that lives only in coding's options row.
    option_cards = [(tag, card) for tag, cards in w.choice_cards.items() for card in cards
                    if str(card).startswith(str(options.body) + '.')]
    tag = option_cards[0][0]
    filter_now(w, tag)
    assert options.expanded
    filter_now(w, '')
    assert not options.expanded


def test_refresh_keeps_the_search(ui):
    w, _, _ = ui
    open_models(w)
    filter_now(w, 'coder')
    shown = packed_tags(w)
    w.build_catalog_rows(w._catalog)
    pump(w)
    assert packed_tags(w) == shown


def test_apply_plan_names_the_models(ui):
    w, _, _ = ui
    open_models(w)
    w.set_selection('recommended')
    plan = w.choice_plan.get()
    first = sorted(w._plan['install'])[0]
    from apps.shared.models_view import model_display_name
    assert model_display_name(first, limit=w.PLAN_NAME_LIMIT) in plan
    if len(w._plan['install']) > w.PLAN_NAMES_SHOWN:
        assert f"외 {len(w._plan['install']) - w.PLAN_NAMES_SHOWN}개" in plan


def test_removal_plan_names_what_will_be_deleted(ui):
    w, svc, _ = ui
    tag = store_model(svc, name='personal-custom')
    open_models(w)
    pump(w, lambda: tag in w.choice_vars)
    w.choice_vars[tag].set(False)
    w.update_choice_summary()
    assert '삭제 대상' in w.choice_plan.get() and 'personal-custom' in w.choice_plan.get()


# ── tools ───────────────────────────────────────────────────────────────
def test_tool_cards_sit_side_by_side_on_a_wide_window(ui):
    w, _, _ = ui
    w.root.geometry('1400x900')
    w.navigate('tools')
    pump(w)
    w.root.update_idletasks()
    pump(w)
    rows = {int(card.master.grid_info()['row']) for card in w.tool_cards.values()}
    assert len(rows) < len(w.tool_cards)


def test_clicking_a_tool_card_opens_it(ui):
    w, _, _ = ui
    w.navigate('tools')
    pump(w)
    card = w.tool_cards['calendar']
    card.event_generate('<Button-1>', x=5, y=5)
    pump(w)
    assert w.current_tool == 'calendar'


def test_open_tool_switches_from_its_title(ui):
    w, _, _ = ui
    w.navigate('tools')
    w.open_tool('calendar')
    pump(w)
    assert w.tool_choice.get() == '일정·할 일'
    w.tool_choice.set('알림·리마인더')
    w.tool_title.event_generate('<<ComboboxSelected>>')
    pump(w)
    assert w.current_tool == 'reminders'
    assert w.tool_frames['reminders'].winfo_ismapped()
    assert not w.tool_frames['calendar'].winfo_manager()


# ── GPU panel: width and estimate ───────────────────────────────────────
def settle(w, rounds=10):
    for _ in range(rounds):
        w.root.update()


def test_gpu_panel_is_wider_by_default_on_a_roomy_window(ui):
    from apps.shared.models_view import SIDE_DEFAULT_WIDTH
    w, _, _ = ui
    w.root.wm_geometry('1800x1000')
    open_models(w)
    settle(w)
    assert w.model_side.winfo_width() >= SIDE_DEFAULT_WIDTH - 2


def test_dragging_resizes_the_panel_within_bounds_and_remembers(ui):
    from apps.shared.models_view import SIDE_MIN_WIDTH
    w, svc, _ = ui
    w.root.wm_geometry('1800x1000')
    open_models(w)
    settle(w)
    handle = w.model_side_handle
    start = w.model_side.winfo_width()
    handle.event_generate('<ButtonPress-1>', x=2, y=10, rootx=1000, rooty=10)
    handle.event_generate('<B1-Motion>', x=2, y=10, rootx=900, rooty=10)
    handle.event_generate('<ButtonRelease-1>', x=2, y=10, rootx=900, rooty=10)
    settle(w)
    assert w.model_side.winfo_width() == pytest.approx(start + 100, abs=3)
    w.set_model_side_width(10)
    settle(w)
    assert w.model_side.winfo_width() >= SIDE_MIN_WIDTH - 2
    w.set_model_side_width(start + 100)
    w.save_models_view_preferences()
    pump(w, lambda: svc.settings.models_view_preferences().get('side_width') == start + 100)


def test_saved_width_and_context_come_back(ui):
    w, svc, _ = ui
    svc.settings.set_models_view_preferences({'side_width': 400, 'context': 16384})
    w.root.wm_geometry('1800x1000')
    open_models(w)
    pump(w, lambda: w.gpu_context.get() == '16K')
    settle(w)
    assert w.model_side_user_sized and w.model_side_width == 400


def test_ticking_a_model_shows_its_gpu_estimate_without_forcing_the_panel(ui):
    w, _, _ = ui
    w.root.wm_geometry('900x600')
    open_models(w)
    settle(w)
    assert not w.model_side_visible()
    tag = next(t for t, boxes in w.choice_checkbuttons.items() if boxes and t in w.choice_cards)
    w.choice_checkbuttons[tag][0].invoke()
    pump(w)
    assert w._gpu_inspected_model == tag
    assert not w.model_side_visible()


def test_context_choice_changes_an_installed_models_estimate(ui):
    from gguf_fixture import llama_meta
    from test_gguf_vram_estimate import install
    w, svc, _ = ui
    tag = install(svc.model_dir, 'mine', llama_meta())
    w.show_gpu_advisor({'gpu': None, 'estimates': {},
                        'local': {}, 'loaded_tags': [], 'loaded_known': False})
    snapshot = svc.models.gpu_advisor_snapshot()
    w.navigate('models')
    w.show_gpu_advisor(snapshot)
    w.inspect_model(tag)
    w.gpu_context.set('8K'); w.gpu_context_changed()
    assert 'KV 캐시 1.0 (8K)' in w.gpu_breakdown.get()
    w.gpu_context.set('32K'); w.gpu_context_changed()
    assert 'KV 캐시 4.0 (32K)' in w.gpu_breakdown.get()
