"""Agent 대화창: 진짜 Studio 창 · 진짜 대화 패널 · 진짜 세션에 가짜 App Server 프로세스.

패널 자리에 대역을 세운 테스트는 승인 화면이 대화창을 없애 창 전체가 멈추는 것을
볼 수 없었다. 승인은 워커 스레드가 화면에 묻는 경로라 mainloop 위에서 돌린다.
"""
import sys
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

pytest.importorskip('tkinter')

import tkinter as tk  # noqa: E402
from test_desktop_services import make  # noqa: E402

SERVER = Path(__file__).parent / 'fixtures' / 'fake_app_server.py'


@pytest.fixture
def studio(tmp_path, monkeypatch):
    from apps.shared.window import DesktopWindow
    from core.agent import AgentBinding
    from integrations.desktop import DesktopBackend
    from launcher import network_policy
    from launcher.agent.chat_session_controller import ChatSessionController
    from launcher.agent.interpreter_backend import OpenInterpreterBackend
    from launcher.agent.runtime_coordinator import RuntimeCoordinator
    from launcher.agent.service import AgentService

    class Interpreter(OpenInterpreterBackend):
        def _command(self):
            return [sys.executable, str(SERVER)]

        def _runtime_available(self, config):
            return True

    svc, backend = make(tmp_path)
    real = DesktopBackend(tmp_path / 'environment', tmp_path / 'models', tmp_path)
    workspace = tmp_path / 'ws'
    workspace.mkdir()

    def agent_open(presenter, network, project, cancel=None, search=False):
        coordinator = RuntimeCoordinator(
            env=tmp_path, profile=NS(name='x', system_message=''), workspace=workspace,
            mode='host', selected_network=network_policy.NetworkMode.DIRECT, model_tag='m',
            run_mem='2g', run_cpus='1', command=[], service=AgentService(Interpreter()))
        return AgentBinding(
            coordinator, ChatSessionController,
            lambda event: presenter.confirm_during_session('승인', str(event.data['command']), 2),
            {'workspace': str(workspace), 'mode': 'host', 'network': 'direct', 'model': 'm',
             'memory': '2g', 'cpus': '1', 'profile': 'x'})

    backend.agent_open = agent_open
    backend.create_presenter = real.create_presenter
    backend.create_agent_panel = real.create_agent_panel
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Real Tk requires DISPLAY; run with Xvfb on Linux')
    window = DesktopWindow('studio', svc, root=root, start_polling=True)
    window.workspace = workspace
    window.navigate('agent')
    window.start_agent()
    wait(window, lambda: window.agent_panel is not None)
    yield window
    if not window.closed:
        window.request_close()
        wait(window, lambda: window.closed, timeout=15)


def wait(window, predicate, timeout=10):
    """Run the real main loop until ``predicate`` holds."""
    deadline = time.monotonic() + timeout
    result = []

    def look():
        if predicate():
            result.append(True)
            window.root.quit()
        elif time.monotonic() > deadline:
            window.root.quit()
        else:
            window.root.after(20, look)

    if predicate():
        return
    window.root.after(20, look)
    try:
        window.root.mainloop()
    except tk.TclError:
        pass
    assert result or predicate(), 'UI condition did not settle'


def send(window, text):
    window.agent_panel._input.insert('1.0', text)
    window.agent_panel._fire_input()


def click(menu, label):
    """Click the card the way a mouse does; the answer removes it mid-click."""
    widgets = [menu.frame]
    while widgets:
        widget = widgets.pop()
        widgets += widget.winfo_children()
        if isinstance(widget, tk.Label) and widget.cget('text') == label:
            widget.update()
            widget.event_generate('<Button-1>')
            return
    raise AssertionError('no card: ' + label)


def conversation(window):
    return window.agent_panel._log.get('1.0', 'end')


def test_a_streamed_answer_reads_as_sentences(studio):
    send(studio, 'hello')
    wait(studio, lambda: 'Turn completed' in conversation(studio))
    assert '네, 파일을 만들었습니다.\n두 번째 답\nTurn completed\n' in conversation(studio)


@pytest.mark.parametrize('label, decision', [('계속 진행', 'accept'), ('취소', 'decline')])
def test_an_approval_returns_to_the_same_conversation(studio, label, decision):
    send(studio, 'approve')
    host = studio.hosts['agent']
    panel = studio.agent_panel
    wait(studio, lambda: host._current is not panel)
    assert panel._log.winfo_exists() and not panel.frame.winfo_ismapped()

    click(host._current, label)
    wait(studio, lambda: 'Turn completed' in conversation(studio))

    assert host._current is panel
    studio.root.update()
    assert panel.frame.winfo_ismapped()
    assert '결정=' + decision in conversation(studio)


def test_the_window_closes_while_an_approval_is_waiting(studio):
    send(studio, 'approve')
    wait(studio, lambda: studio.hosts['agent']._current is not studio.agent_panel)
    studio.request_close()
    wait(studio, lambda: studio.closed, timeout=15)


def test_a_failed_turn_says_why(studio):
    send(studio, 'fail')
    wait(studio, lambda: '작업 실패: model not found' in conversation(studio))
    assert 'Turn completed' not in conversation(studio)


def test_text_sent_during_a_turn_returns_to_the_input_box(studio):
    send(studio, 'hold')
    wait(studio, lambda: not studio.runner.busy('agent.input'))
    send(studio, '두 번째 지시')
    box = studio.agent_panel._input
    wait(studio, lambda: box.get('1.0', 'end-1c') == '두 번째 지시')


def test_files_the_agent_makes_appear_in_the_list(studio):
    (studio.workspace / 'made.txt').write_text('x', encoding='utf-8')
    names = studio.agent_panel._file_list
    wait(studio, lambda: any('made.txt' in row for row in names.get(0, 'end')))


def test_one_message_that_cannot_be_drawn_does_not_stop_the_window(studio, monkeypatch):
    def broken(*_args):
        raise tk.TclError('invalid command name')
    monkeypatch.setattr(studio.agent_panel, 'append_message', broken)
    ticks = studio._ticks
    studio.services.events.emit('agent.event', {
        'session': studio.agent_session.id, 'level': 'info', 'message': 'x'})
    wait(studio, lambda: studio._ticks > ticks + 3)


@pytest.mark.parametrize('enabled', [True, False])
def test_the_run_log_keeps_the_conversation_only_when_logging_is_on(monkeypatch, enabled):
    from launcher import settings_store
    from launcher.core import lifelog
    from launcher.presenter.gui.chat_panel import ChatPanel
    monkeypatch.setattr(settings_store, 'load', lambda *a: NS(logging_enabled=enabled))
    lines = []
    monkeypatch.setattr(lifelog, 'log', lambda level, message: lines.append(message))
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Real Tk requires DISPLAY; run with Xvfb on Linux')
    try:
        panel = ChatPanel(root)
        panel.append_message('user', '> 질문')
        panel.append_stream('stdout', '답')
        panel.append_stream('stdout', '변')
        panel.append_message('info', '끝')
    finally:
        root.destroy()
    assert lines == (['[user] > 질문', '[stdout] 답변', '[info] 끝'] if enabled else [])


def test_the_file_list_shows_folders_first_and_stops_at_200(tmp_path):
    from launcher.presenter.gui.chat_panel import ChatPanel
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Real Tk requires DISPLAY; run with Xvfb on Linux')
    try:
        for number in range(250):
            (tmp_path / ('File%03d.txt' % number)).touch()
        (tmp_path / 'zeta').mkdir()
        (tmp_path / 'Alpha').mkdir()
        panel = ChatPanel(root, workspace=tmp_path)
        panel.refresh_files()
        rows = panel._file_list.get(0, 'end')
        assert rows[:3] == ('📁 Alpha', '📁 zeta', '📄 File000.txt')
        assert len(rows) == 200
    finally:
        root.destroy()
