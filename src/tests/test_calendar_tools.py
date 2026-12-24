"""캘린더의 핵심 규칙. 모델, 외부 API, Windows 알림 창 없이 검증합니다."""
from datetime import datetime, timedelta

import pytest

from services.tools.calendar import CalendarService, latest_occurrence, next_occurrence


def test_basic_calendar_crud_and_task_completion(tmp_path):
    service = CalendarService(tmp_path / 'tools' / 'calendar' / 'items.json')
    item = service.add(title='미팅', start_at='2026-11-30 10:00', remind_minutes=10)
    task = service.add(title='보고서', start_at='2026-11-30 12:00', kind='task')
    assert len(service.list_items()) == 2
    service.set_done(task['id'], True)
    assert next(x for x in service.list_items() if x['id'] == task['id'])['done'] is True
    service.update(item['id'], title='기획 미팅', start_at='2026-12-01 10:00', remind_minutes=5)
    assert service.list_items()[0]['title'] == '기획 미팅'
    service.delete(task['id'])
    assert len(service.list_items()) == 1


def test_due_once_even_when_claimed_twice(tmp_path):
    service = CalendarService(tmp_path / 'items.json')
    service.add(title='일정', start_at='2026-11-22 13:00', remind_minutes=10)
    now = datetime(2026, 11, 22, 12, 50)
    assert len(service.claim_due(now=now)) == 1
    assert service.claim_due(now=now) == []


def test_due_not_before_reminder_and_skip_old(tmp_path):
    service = CalendarService(tmp_path / 'items.json')
    service.add(title='알람', start_at='2026-11-22 13:00', remind_minutes=5)
    assert service.claim_due(now=datetime(2026, 11, 22, 12, 54)) == []
    assert service.claim_due(now=datetime(2026, 11, 25, 12, 00)) == []


def test_a_long_missed_reminder_still_fires_while_the_event_is_ahead(tmp_path):
    service = CalendarService(tmp_path / 'items.json')
    service.add(title='병원', start_at='2026-12-25 09:00', remind_minutes=1440)
    # 알림 시각(전날 09:00)에 PC 가 꺼져 있었고 13시간 뒤에 켰다.
    due = service.claim_due(now=datetime(2026, 12, 24, 22, 0))
    assert [item['title'] for item in due] == ['병원']
    assert service.claim_due(now=datetime(2026, 12, 25, 8, 59)) == []


def test_reminder_popups_stay_until_confirmed_and_do_not_overlap():
    tk = pytest.importorskip('tkinter')
    from services.tools.reminder_worker import ReminderPopups
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Real Tk requires DISPLAY; run with Xvfb on Linux')
    try:
        root.withdraw()
        delays = []
        after = root.after
        root.after = lambda ms, *a: delays.append(ms) or after(ms, *a)
        popups = ReminderPopups(root)
        long_one = popups.show({'id': 'a', 'title': '아주 긴 제목 ' * 15, 'occurrence_at': '2026-12-25T09:00'})
        second = popups.show({'id': 'b', 'title': '회의', 'occurrence_at': '2026-12-25T10:00'})
        root.update()
        assert delays == []
        assert long_one.winfo_height() >= long_one.winfo_reqheight()
        assert second.winfo_y() + second.winfo_height() <= long_one.winfo_y()
        # 같은 일정의 다음 회차는 확인하지 않은 창을 대신한다.
        popups.show({'id': 'a', 'title': '운동', 'occurrence_at': '2026-12-26T09:00'})
        assert not long_one.winfo_exists()
        popups.close('b')
        assert list(popups.active) == ['a']
    finally:
        root.destroy()


def test_daily_weekly_and_monthly_boundaries():
    start = datetime(2026, 1, 31, 9, 0)
    assert latest_occurrence(start, 'monthly', datetime(2026, 2, 28, 10, 0)) == datetime(2026, 2, 28, 9, 0)
    assert next_occurrence(start, 'monthly', datetime(2026, 2, 28, 10, 0)) == datetime(2026, 3, 31, 9, 0)
    assert latest_occurrence(start, 'daily', start + timedelta(days=2, hours=2)) == start + timedelta(days=2)
    assert latest_occurrence(start, 'weekly', start + timedelta(days=15)) == start + timedelta(days=14)


def test_weekly_due_fires_only_for_new_occurrence(tmp_path):
    service = CalendarService(tmp_path / 'items.json')
    service.add(title='운동', start_at='2026-11-23 19:00', repeat='weekly', remind_minutes=0)
    assert len(service.claim_due(now=datetime(2026, 11, 23, 19))) == 1
    assert service.claim_due(now=datetime(2026, 11, 23, 19)) == []
    assert len(service.claim_due(now=datetime(2026, 11, 30, 19))) == 1


def test_task_cannot_repeat_and_bad_input_rejected(tmp_path):
    service = CalendarService(tmp_path / 'items.json')
    with pytest.raises(ValueError):
        service.add(title='매일 작업', kind='task', start_at='2026-11-22 12:00', repeat='daily')
    with pytest.raises(ValueError):
        service.add(title='A', start_at='내일 아침')


def test_due_reset_after_edited_time(tmp_path):
    service = CalendarService(tmp_path / 'items.json')
    item = service.add(title='A', start_at='2026-11-22 13:00', remind_minutes=0)
    service.claim_due(now=datetime(2026, 11, 22, 13))
    service.update(item['id'], title='A', start_at='2026-11-22 15:00', remind_minutes=0)
    assert len(service.claim_due(now=datetime(2026, 11, 22, 15))) == 1


def test_read_does_not_create_files(tmp_path):
    path = tmp_path / 'items.json'
    service = CalendarService(path)
    assert service.list_items() == []
    assert not path.exists()

# ── optional MCP adapter (docs/LOCAL_CALENDAR.md) ────────────────────────

def _fake_fastmcp(monkeypatch):
    import sys
    import types

    class FastMCP:
        def __init__(self, name):
            self.name, self.tools = name, {}

        def tool(self):
            def register(fn):
                self.tools[fn.__name__] = fn
                return fn
            return register

    server = types.ModuleType('mcp.server.fastmcp')
    server.FastMCP = FastMCP
    monkeypatch.setitem(sys.modules, 'mcp', types.ModuleType('mcp'))
    monkeypatch.setitem(sys.modules, 'mcp.server', types.ModuleType('mcp.server'))
    monkeypatch.setitem(sys.modules, 'mcp.server.fastmcp', server)


def test_calendar_mcp_explains_the_missing_optional_package(monkeypatch, tmp_path):
    import sys
    from services.tools import calendar_mcp
    monkeypatch.setitem(sys.modules, 'mcp', None)
    with pytest.raises(RuntimeError, match='mcp'):
        calendar_mcp.create_server(CalendarService(tmp_path / 'items.json'))


def test_calendar_mcp_reads_freely_but_writes_only_when_allowed(monkeypatch, tmp_path):
    from services.tools import calendar_mcp
    _fake_fastmcp(monkeypatch)
    service = CalendarService(tmp_path / 'items.json')
    tools = calendar_mcp.create_server(service).tools

    monkeypatch.delenv('LOCALAI_CALENDAR_MCP_WRITE', raising=False)
    assert tools['list_calendar_items']() == []
    with pytest.raises(PermissionError):
        tools['add_calendar_item']('미팅', '2026-11-30 10:00')
    assert service.list_items() == []

    monkeypatch.setenv('LOCALAI_CALENDAR_MCP_WRITE', '1')
    item = tools['add_calendar_item']('미팅', '2026-11-30 10:00')
    assert tools['delete_calendar_item'](item['id']) == 'deleted'
    assert service.list_items() == []
