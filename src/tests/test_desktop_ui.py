"""Real Tk integration tests; external runtimes are deliberately injected."""
import gc
import time
from pathlib import Path
import pytest
from test_desktop_services import make


def pump(window, predicate=lambda:True, timeout=3):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        window.root.update()
        if predicate(): return
        time.sleep(.01)
    raise AssertionError('UI condition did not settle')


@pytest.fixture
def ui(tmp_path):
    # Finalize prior Tk cycles on the GUI thread, never a new executor worker.
    gc.collect()
    tk = pytest.importorskip('tkinter')
    from apps.shared.window import DesktopWindow
    svc,backend=make(tmp_path)
    try: root=tk.Tk()
    except tk.TclError: pytest.skip('Real Tk requires DISPLAY; run with Xvfb on Linux')
    window=DesktopWindow('studio',svc,root=root,start_polling=False)
    yield window,svc,backend
    window.runner.shutdown()
    window._unsubscribe()
    svc.close()
    try: root.after_cancel(window._timer)
    except tk.TclError: pass
    try: root.destroy()
    except tk.TclError: pass


def test_all_studio_pages_are_persistent(ui):
    w,_,_=ui
    expected={'home','chat','agent','tools','models','network','system','settings','setup'}
    assert set(w.pages)==expected
    for key in expected:
        page=w.pages[key];w.navigate(key);pump(w)
        assert w.pages[key] is page and page.winfo_exists()


def test_chat_start_invokes_shared_service_without_installer(ui):
    w,svc,backend=ui
    w.session_mode.set('block');w.start_chat()
    pump(w,lambda:svc.chat.started)
    assert ('chat','') in backend.calls
    assert not any(c[0]=='search' for c in backend.calls)
    assert svc.chat.url=='http://127.0.0.1:3001'


def test_model_table_uses_real_index(ui):
    import json
    w,svc,_=ui
    blobs=svc.model_dir/'blobs';blobs.mkdir()
    (blobs/('sha256-'+'a'*64)).write_bytes(b'weights')
    m=svc.model_dir/'manifests'/'registry.ollama.ai'/'library'/'demo';m.mkdir(parents=True)
    (m/'latest').write_text(json.dumps({'layers':[{'digest':'sha256:'+'a'*64,'size':7,'mediaType':'application/vnd.ollama.image.model'}]}))
    w.refresh_models();pump(w,lambda:bool(w.model_tree.get_children()))
    values=w.model_tree.item(w.model_tree.get_children()[0])['values']
    assert values[0]=='demo:latest'
    assert (svc.model_dir/'MODEL_INDEX.json').exists()


def test_project_save_round_trips_without_copying_workspace(ui,tmp_path):
    w,svc,_=ui
    w.project_fields['id'].set('demo')
    w.project_fields['name'].set('Demo')
    w.project_fields['workspace_path'].set(str(tmp_path))
    w.save_project();pump(w,lambda:svc.projects.get('demo') is not None)
    assert svc.projects.get('demo').workspace_path==str(tmp_path)
    assert not (tmp_path/'anythingllm').exists()


def test_settings_change_is_shared_not_live_reconfiguration(ui):
    w,svc,backend=ui
    w.settings_scope.set('chat');w.settings_mode.set('tor');w.save_settings()
    pump(w,lambda:svc.settings.network_mode(app='chat').value=='tor')
    assert backend.calls==[]


def test_busy_duplicate_operation_is_not_scheduled(ui):
    import threading
    w,_,_=ui;done=threading.Event()
    assert w.run_task('example',lambda:done.wait(1))
    assert not w.run_task('example',lambda:None)
    done.set();pump(w,lambda:not w.runner.busy('example'))


def test_health_refresh_is_quiet_and_activity_log_is_taller(ui):
    w,_,_=ui
    # The log is eight lines in a desktop-sized window and gives lines back to the
    # page in a short one (activity_lines); it is never cut below three.
    w.root.wm_geometry('1300x900');pump(w,lambda:w.root.winfo_height()>=860)
    pump(w,lambda:int(w.activity.cget('height'))>=8)
    w.root.wm_geometry('1300x600');pump(w,lambda:w.root.winfo_height()<=600)
    pump(w,lambda:3<=int(w.activity.cget('height'))<8)
    w.refresh_health()
    pump(w,lambda:not w.runner.busy('health'))
    contents=w.activity.get('1.0','end')
    assert 'health ...' not in contents
    assert 'health completed' not in contents


def test_setup_choices_run_in_the_same_window_and_stream_activity(ui):
    w,svc,backend=ui
    w.navigate('setup')
    w.setup_sandbox.set(False)
    w.setup_build.set(False)
    w.setup_search.set(True)

    w.repair()
    pump(w,lambda:not w.runner.busy('setup.repair'))

    assert ('setup', {'sandbox':False,'build':False,'search':True}) in backend.calls
    activity=w.activity.get('1.0','end-1c')
    assert 'installer: shared runtime' in activity
    assert '완료' in w.setup_status.get()
    assert str(w.setup_start_button.cget('state'))=='normal'
    assert str(w.setup_cancel_button.cget('state'))=='disabled'
    assert svc.owner.owned is False


def test_cli_setup_flags_are_reflected_in_the_same_setup_form(ui):
    w,svc,backend=ui
    w.apply_setup_cli_options(
        skip_sandbox=True,
        skip_build=False,
        skip_search=True,
    )
    assert w.setup_options()=={
        'sandbox':False,
        'build':False,
        'search':False,
    }
    assert str(w.setup_build_check.cget('state'))=='disabled'


def test_manual_health_refresh_reports_a_useful_summary(ui):
    w,_,_=ui
    w.refresh_health(fresh=True)
    pump(w,lambda:not w.runner.busy('health'))
    contents=w.activity.get('1.0','end')
    assert '상태 확인 중' in contents
    assert '상태 확인 완료' in contents
    assert 'Ollama=' in contents and 'Docker=' in contents


def test_shutdown_does_not_destroy_ui_before_workers_finish(ui):
    import threading
    w,_,_=ui;done=threading.Event()
    w.run_task('example',lambda:done.wait(2))
    w.request_close()
    pump(w)
    assert w.root.winfo_exists()
    done.set()
    # The window owns final destruction; fixture tolerates an already closed root.
    deadline=time.monotonic()+3
    while not w.closed and time.monotonic()<deadline:
        w.root.update();time.sleep(.01)
    assert w.closed


def test_failed_shutdown_restores_the_previous_background_polling_state():
    import threading
    from apps.shared.window import DesktopWindow

    class Button:
        def __init__(self):
            self.states = []
        def configure(self, **kwargs):
            self.states.append(kwargs.get('state'))

    for was_polling in (True, False):
        window = DesktopWindow.__new__(DesktopWindow)
        window.closing = True
        window._shutdown_started = True
        window._polling = False
        window._polling_before_close = was_polling
        window.runner = type('Runner', (), {'cancel': threading.Event()})()
        window.runner.cancel.set()
        button = Button()
        window.nav = {'home': button}
        messages = []
        window.log = messages.append

        window._restore_after_failed_close(RuntimeError('shutdown not verified'))

        assert window.closing is False
        assert window._shutdown_started is False
        assert window._polling is was_polling
        assert window.runner.cancel.is_set() is False
        assert button.states == ['normal']
        assert 'retry Session stop' in messages[-1]


@pytest.mark.parametrize('app,primary', [('chat','chat'),('interpreter','agent'),('setup','setup'),('studio','home')])
def test_app_specs_have_independent_primary_views(app,primary):
    from apps.shared.specs import SPECS
    assert SPECS[app].primary==primary
    assert primary in SPECS[app].pages


def test_cli_help_does_not_load_runtime():
    import subprocess,sys
    for app in ('studio','chat','interpreter','setup'):
        p=subprocess.run([sys.executable,'-m','apps.'+app,'--help'],capture_output=True,text=True)
        assert p.returncode==0 and 'LocalAI' in p.stdout


def test_apps_do_not_import_backend_or_process_commands():
    import ast
    root=Path(__file__).resolve().parents[1]/'apps'
    assert root.exists()
    for path in root.rglob('*.py'):
        tree=ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            names=[node.module or ''] if isinstance(node,ast.ImportFrom) else [v.name for v in node.names] if isinstance(node,ast.Import) else []
            assert not any(n.split('.')[0] in {'integrations','launcher','installer','subprocess'} for n in names),str(path)


def test_settings_view_loads_the_saved_scope(ui):
    w,svc,_=ui
    svc.settings.set_network_mode('tor')
    w.navigate('settings')
    assert w.settings_mode.get()=='tor'


def test_selected_project_is_reloaded_before_start(ui,tmp_path):
    from core.projects.model import Project
    w,svc,_=ui
    svc.projects.save(Project(id='demo',name='Demo',workspace_path=str(tmp_path),network_mode='warp'))
    w.load_projects();w.project_id.set('demo')
    svc.projects.save(Project(id='demo',name='Demo',workspace_path=str(tmp_path),network_mode='tor'))
    assert w.selected_mode('chat')=='tor'


# ── what the Chat page says while it is starting ─────────────────────────
# Ollama and Docker come up as part of Chat start, and both can take a long
# time. The readiness box only ever showed messages tagged service='chat', so
# a ninety-second Docker Desktop boot and every Ollama message went to the
# activity log instead, and the page sat on one unchanging line.

def test_chat_readiness_shows_the_whole_preparation_trail(ui):
    w,svc,backend=ui
    def prepare(mode,log,cancel=None):
        log('Docker 데몬이 응답하지 않습니다 — 자동 시작 시도')
        backend.mode=mode
        return True
    backend.prepare_network=prepare
    backend.inference.ensure_running=lambda log=None:(log and log('Ollama 가동 확인 (3초)')) or 'http://x'
    w.session_mode.set('block');w.start_chat()
    # Wait for the trail itself, not for the worker: the service finishing and
    # the Tk timer draining what it emitted are two different moments.
    pump(w,lambda:svc.chat.started and len(w._chat_progress)>3)
    # The box carries the success summary once Chat is up; the trail it showed
    # on the way there is what these two messages had to reach.
    trail='\n'.join(w._chat_progress)
    assert 'Docker 데몬이 응답하지 않습니다' in trail, trail
    assert 'Ollama 가동 확인' in trail, trail


def test_a_failed_chat_start_leaves_the_reason_on_the_page(ui):
    w,svc,backend=ui
    backend.images=False
    w.session_mode.set('block');w.start_chat()
    pump(w,lambda:'실패' in w.chat_text.get('1.0','end-1c'))
    shown=w.chat_text.get('1.0','end-1c')
    assert '[3/5]' in shown or 'Setup' in shown, shown
    # The page must not keep claiming a start is in progress afterwards.
    assert w._chat_starting is False


def test_closing_interrupts_an_agent_turn_instead_of_waiting_it_out(ui):
    """A model turn can run for minutes, and shutdown queued behind it with no
    way for the user to get the window to close."""
    import threading
    from test_desktop_session import binding
    w,svc,backend=ui
    b,state=binding()
    interrupted=threading.Event()
    b.coordinator.stop_service=lambda:interrupted.set() or 'cancelled'
    backend.agent_open=lambda presenter,network,project,**kw:b
    w.session_mode.set('direct');w.start_agent()
    pump(w,lambda:svc.agent.opened)
    w.request_close()
    pump(w,interrupted.is_set)
    assert interrupted.is_set()


# ── the layout must not starve the controls ──────────────────────────────
# pack hands out what is left over, and when nothing is left it takes it from
# whatever it placed last. That put the primary action of the model screen -
# "선택대로 적용" - at one pixel tall: still present, still answering a click,
# but nowhere near where it was drawn. This walks every page at the window's
# own documented minimum size and insists the controls are still controls.

CONTROLS = ('TButton', 'TCheckbutton', 'TRadiobutton', 'TCombobox', 'TEntry')


def every_widget(node, out):
    out.append(node)
    for child in node.winfo_children():
        every_widget(child, out)


def on_a_hidden_tab(widget, notebooks):
    node, child = widget, None
    while node is not None:
        if str(node) in notebooks and child is not None:
            if str(child) != notebooks[str(node)].select():
                return True
        child, node = node, getattr(node, 'master', None)
    return False


def test_no_control_is_squeezed_to_nothing_at_the_minimum_window_size(ui):
    w,svc,backend=ui
    w.root.update();w.root.wm_geometry('880x560')
    pump(w,lambda:w.root.winfo_height()<=560)
    starved=[]
    for key in w.spec.pages:
        w.navigate(key);pump(w)
        book={'chat':getattr(w,'chat_tabs',None),'models':getattr(w,'model_tabs',None)}.get(key)
        for tab in (list(book.tabs()) if book is not None else [None]):
            if tab is not None:book.select(tab);pump(w)
            nodes=[];every_widget(w.pages[key],nodes)
            notebooks={str(n):n for n in nodes if n.winfo_class()=='TNotebook'}
            for node in nodes:
                if node.winfo_class() not in CONTROLS:continue
                if on_a_hidden_tab(node,notebooks) or not node.winfo_ismapped():continue
                if node.winfo_height()<18:
                    label=node.cget('text') if node.winfo_class()!='TEntry' else ''
                    starved.append('%s %s(%s) %dpx' % (key,node.winfo_class(),label,node.winfo_height()))
    assert starved==[],'쓸 수 없을 만큼 눌린 컨트롤:\n  '+'\n  '.join(starved)


def test_chat_button_clicks_do_not_get_page_auto_scroll_focus_hooks(ui):
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    nodes=[];every_widget(w.pages['chat'],nodes)
    buttons=[node for node in nodes
             if node.winfo_class()=='TButton'
             and str(node.cget('text')).startswith('Chat 시작')]
    assert buttons, 'Chat 시작 button not found'
    assert buttons[0].bind('<FocusIn>') in ('', None), (
        'button focus must not move the surrounding Chat page'
    )


def test_the_wheel_handler_is_not_stacked_again_on_every_refresh(ui):
    """The catalogue rebinds after each redraw; add='+' used to keep the old
    handler too, so one notch eventually scrolled several pages at once."""
    w,svc,backend=ui
    w.navigate('models');pump(w)
    area=w.page_scrolls['models.choose']
    for _ in range(4):area.bind_content()
    handlers=[line for line in area.canvas.bind('<MouseWheel>').split('\n') if line.strip()]
    assert len(handlers)<=1,handlers


def test_a_tree_keeps_its_own_wheel_and_hands_it_to_the_page_only_at_its_end(ui):
    """칸이 더 스크롤할 수 있으면 칸이 휠을 쓰고(페이지가 가로채지 않음), 끝에 닿으면 페이지가 이어서 내려간다.
    예전에는 칸 위에서 페이지가 전혀 움직이지 않아 작은 표 아래의 단추로 내려갈 수 없었다."""
    from types import SimpleNamespace
    w,svc,backend=ui
    w.navigate('models');pump(w)
    w.model_tabs.select(w.model_pages['disk']);pump(w)
    area=w.page_scrolls['models.choose']
    tree=w.model_tree
    can_scroll=SimpleNamespace(widget=SimpleNamespace(yview=lambda:(0.2,0.6)),delta=-120,num=None)
    assert area._chain(can_scroll) is None,'the page must not take the wheel while the tree can still scroll'
    at_end=SimpleNamespace(widget=SimpleNamespace(yview=lambda:(0.4,1.0)),delta=-120,num=None)
    calls=[]
    area._wheel=lambda event:calls.append(event) or 'break'
    assert area._chain(at_end)=='break' and calls==[at_end]
    bound=[line for line in tree.bind('<MouseWheel>').split('\n') if line.strip()]
    assert len(bound)<=1,'one handler, never stacked'


def test_the_wheel_never_changes_a_combobox_value(ui):
    """페이지를 휠로 내리다 포인터가 모델 칸을 지나가면 고른 모델이 바뀌었다. 값은 클릭으로만 바뀐다."""
    w,svc,backend=ui
    for sequence in ('<MouseWheel>','<Button-4>','<Button-5>'):
        assert 'break' in w.root.bind_class('TCombobox',sequence)
    from tkinter import ttk
    box=ttk.Combobox(w.root,values=('a','b','c'),state='readonly');box.set('a');box.pack();pump(w)
    box.event_generate('<MouseWheel>',delta=-120);box.event_generate('<Button-5>');pump(w)
    assert box.get()=='a'
    box.destroy()


def test_the_activity_log_folds_away_and_comes_back(ui):
    """Eight lines of log is a quarter of the window at its minimum size."""
    w,svc,backend=ui
    w.root.update();w.root.wm_geometry('880x560')
    pump(w,lambda:w.root.winfo_height()<=560)
    w.navigate('models');pump(w)
    assert not w._activity_visible
    folded=w.page_area.winfo_height()
    w.toggle_activity();pump(w)
    opened=w.page_area.winfo_height()
    assert folded>opened,'folding the log has to give its space to the page'
    w.toggle_activity();pump(w)
    assert w.page_area.winfo_height()==folded,'and folding it again restores the workspace'


def test_the_folded_choice_is_remembered(ui):
    w,svc,backend=ui
    assert svc.settings.activity_visible() is False
    w.toggle_activity()
    pump(w,lambda:not w.runner.busy())
    assert svc.settings.activity_visible() is True
    w.toggle_activity()
    pump(w,lambda:not w.runner.busy())
    assert svc.settings.activity_visible() is False


def test_explanations_rewrap_to_the_width_they_actually_have(ui):
    """Every wraplength was a pixel count picked for a wide window; narrower
    than that and the sentence explaining a button was simply cut off."""
    w,svc,backend=ui
    w.navigate('models')
    # A notebook pane that has never been shown is one pixel wide, so ask the
    # tab the user is actually looking at.
    w.model_tabs.select(w.model_pages['choose']);pump(w)
    w.root.wm_geometry('1280x860')
    pump(w,lambda:w.model_pages['choose'].winfo_width()>900)
    wide=int(w.choice_storage_label.cget('wraplength'))
    w.root.wm_geometry('880x560')
    pump(w,lambda:w.model_pages['choose'].winfo_width()<800)
    narrow=int(w.choice_storage_label.cget('wraplength'))
    assert narrow<wide,'the label kept a width the window no longer has: %s/%s'%(narrow,wide)


# ── telling the user when it is ready ────────────────────────────────────
# Readiness was signalled by one button losing its disabled look, and the
# explanation lived in a log box further down the page. Nobody watches a button
# for a change of shade, so the page now says the state in words, from the
# moment it opens, next to the buttons it is talking about.

def state_of(label):
    return str(label.cget('style')).split('.')[0]


def test_the_chat_page_says_what_to_do_before_anything_is_pressed(ui):
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    assert state_of(w.chat_status)=='Waiting'
    assert 'Chat 시작' in w.chat_state.get(),w.chat_state.get()


def test_becoming_ready_changes_the_words_and_the_button_together(ui):
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    w.session_mode.set('block');w.start_chat()
    pump(w,lambda:svc.chat.started and state_of(w.chat_status)=='Ready')
    assert str(w.chat_open_button.cget('state'))=='normal'
    assert 'Chat' in str(w.chat_open_button.cget('style')),'the open button becomes the primary action'
    assert '→' in str(w.chat_open_button.cget('text'))
    assert '대화 화면 열기' in w.chat_state.get(),w.chat_state.get()


def test_a_failure_puts_the_reason_on_the_line_not_only_in_the_log(ui):
    w,svc,backend=ui
    backend.images=False
    w.navigate('chat');pump(w)
    w.session_mode.set('block');w.start_chat()
    pump(w,lambda:state_of(w.chat_status)=='Failed')
    assert 'Setup' in w.chat_state.get() or '설치' in w.chat_state.get(),w.chat_state.get()
    assert str(w.chat_open_button.cget('state'))=='disabled'


def test_stopping_the_session_says_how_to_start_again(ui):
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    w.session_mode.set('block');w.start_chat()
    pump(w,lambda:svc.chat.started and state_of(w.chat_status)=='Ready')
    w.stop_sessions()
    pump(w,lambda:state_of(w.chat_status)=='Waiting')
    assert str(w.chat_open_button.cget('state'))=='disabled'
    assert 'Chat 시작' in w.chat_state.get(),w.chat_state.get()


def test_a_stopped_ollama_is_named_on_the_line_rather_than_left_to_guess(ui):
    w,svc,backend=ui
    backend.health=lambda max_age=None:{'ollama':False,'docker':True,'chat_image':True,
                                        'chat':False,'search':False}
    w.navigate('chat');w.refresh_health(fresh=True)
    pump(w,lambda:'Ollama' in w.chat_state.get())
    assert 'Ollama' in w.chat_state.get(),w.chat_state.get()


def test_where_the_models_are_is_reported_next_to_the_status(ui):
    w,svc,backend=ui
    backend.health=lambda max_age=None:{'ollama':True,'docker':True,'chat_image':True,
                                        'chat':False,'search':False,
                                        'ollama_store':'실행 중인 Ollama 는 D:/models 를 씁니다'}
    w.navigate('chat');w.refresh_health(fresh=True)
    pump(w,lambda:'D:/models' in w.chat_state.get())
    assert 'D:/models' in w.chat_text.get('1.0','end-1c')


def test_the_agent_page_has_the_same_line(ui):
    w,svc,backend=ui
    w.navigate('agent');pump(w)
    assert state_of(w.agent_status)=='Waiting'
    assert 'Agent 시작' in w.agent_state.get(),w.agent_state.get()


def test_model_download_progress_is_rendered_inside_the_models_page(ui):
    from types import SimpleNamespace

    w,svc,backend=ui
    w.navigate('models')
    w.model_tabs.select(w.model_pages['choose'])
    pump(w)

    w._handle_event(SimpleNamespace(
        topic='runtime.progress',
        payload={
            'service':'models',
            'model':'demo:latest',
            'status':'pulling layer',
            'completed':25,
            'total':100,
        },
    ))
    pump(w)

    assert float(w.model_progress['value'])==25.0
    assert 'demo:latest' in w.model_progress_text.get()
    assert '25.0%' in w.model_progress_text.get()


def test_translation_progress_names_the_step_and_shows_the_whole_job(ui,monkeypatch):
    """여러 단계 번역: 막대 앞에 '2/4 단계 · 구간 번역', 막대는 전체 진행률, 옆에는 단계 안 진행."""
    from types import SimpleNamespace
    from core.progress import StageTracker
    from apps.shared.job_stages import document_plan

    w,svc,backend=ui
    w.navigate('tools');w.open_tool('translate');pump(w)
    monkeypatch.setattr(w.runner,'busy',lambda key=None:key=='tools.translate')
    steps=StageTracker(document_plan(pre_review=True,auto_review=True))
    snap=steps.report('translate',0.5,'60/120 구간')
    w._handle_event(SimpleNamespace(topic='runtime.progress',payload={
        'service':'translator','done':60,'total':120,'eta':'약 3분 남음','steps':snap.as_dict(),
        'message':'번역 중: 60/120 구간'}))
    pump(w)
    assert w.translation_stage_badge.cget('text')=='2/4 단계 · 구간 번역'
    assert w.translation_progress_label.cget('text')=='전체 %d%% · 60/120 구간 · 약 3분 남음'%snap.percent
    assert abs(w.translation_progress.get()-100*snap.overall)<1e-6
    # 마무리 검수는 막대를 멈추지 않고 다음 단계로 보인다
    w._translation_steps=steps
    w._translation_phase('audit',1,4)
    w._tick();pump(w)
    assert w.translation_stage_badge.cget('text')=='3/4 단계 · 마무리 검수'
    assert '문제 줄 다시 번역 1/4' in w.translation_progress_label.cget('text')
    # 단계 정보가 없는 예전 진행 표시는 단계 표시를 숨긴다
    w.set_translation_progress(3,10,'')
    assert not w.translation_stage_badge.winfo_manager()
    assert w.translation_progress_label.cget('text')=='30% · 3/10'


def test_model_delete_confirmation_stays_inline_without_messagebox(ui,monkeypatch):
    from tkinter import messagebox

    w,svc,backend=ui
    w.navigate('models')
    w.model_tabs.select(w.model_pages['choose'])
    pump(w)
    monkeypatch.setattr(
        messagebox,
        'askyesno',
        lambda *a,**k: pytest.fail('model management must not open a confirmation window'),
    )

    w._catalog={
        'models':[{'tag':'demo:latest','installed':True}],
        'extra_installed':[],
        'recommended':[],
        'plan':{},
        'levels':(),
        'budget_gb':8.0,
    }
    plan={
        'install':[],
        'remove':['demo:latest'],
        'download_gb':0.0,
        'fits':True,
        'free_gb':100.0,
        'storage':{
            'path':str(svc.model_dir),
            'exists':True,
            'shared':True,
            'per_user':False,
        },
    }
    svc.models.plan_changes=lambda tags,installed=None:plan
    w.choice_vars={}
    w.apply_selection()

    assert w._model_confirm_signature==((),('demo:latest',))
    assert '확인' in str(w.apply_button.cget('text'))
    assert '한 번 더' in w.model_progress_text.get()


def test_the_apply_button_is_the_button_and_not_the_row_it_sits_in(ui):
    """ttk accepts state() on a frame without complaint, so storing the row in
    place of the button left "선택대로 적용" enabled with nothing to apply."""
    w,svc,backend=ui
    w.navigate('models');pump(w)
    assert w.apply_button.winfo_class()=='TButton'
    w._catalog={'models':[],'extra_installed':[],'recommended':[],'plan':{},'levels':(),
                'budget_gb':8.0}
    plan={'install':[],'remove':[],'download_gb':0.0,'fits':True,'free_gb':100.0,
          'storage':{'path':str(svc.model_dir),'exists':True,'shared':True,'per_user':False}}
    svc.models.plan_changes=lambda tags,installed=None:plan
    w.update_choice_summary();pump(w)
    assert 'disabled' in w.apply_button.state(),'nothing to apply, nothing to press'
    plan['install']=['a:1'];plan['download_gb']=1.0
    w.update_choice_summary();pump(w)
    assert 'disabled' not in w.apply_button.state()


def test_a_message_that_names_a_screen_carries_the_button_to_it(ui):
    """"모델 화면에서 받으세요" with no way there is half an instruction."""
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    w.set_chat_state('Failed','Chat에 사용할 로컬 Ollama 모델이 없습니다. 모델 화면에서 먼저 받으세요.')
    pump(w)
    action=w.chat_status.action
    assert action.winfo_ismapped(),'the way out has to be on screen'
    assert '모델' in str(action.cget('text'))
    action.invoke();pump(w)
    assert w.current_page=='models'


def test_the_button_goes_away_when_there_is_nothing_to_do(ui):
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    w.set_chat_state('Failed','Chat에 사용할 로컬 Ollama 모델이 없습니다. 모델 화면에서 먼저 받으세요.')
    pump(w)
    assert w.chat_status.action.winfo_ismapped()
    w.set_chat_state('Working','준비 중 · Network 확인 중')
    pump(w)
    assert not w.chat_status.action.winfo_ismapped()


def test_a_missing_image_points_at_setup_instead(ui):
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    w.set_chat_state('Failed','AnythingLLM is not installed. Run RUN.bat --install or Setup / Repair.')
    pump(w)
    assert '설치' in str(w.chat_status.action.cget('text'))
    w.chat_status.action.invoke();pump(w)
    assert w.current_page=='setup'


def test_an_ollama_with_nothing_installed_is_named_before_anything_is_pressed(ui):
    w,svc,backend=ui
    backend.health=lambda max_age=None:{'ollama':True,'docker':True,'chat_image':True,
        'chat':False,'search':False,
        'ollama_store':'실행 중이지만 설치된 로컬 모델이 없습니다 · 모델 화면에서 먼저 받으세요'}
    w.navigate('chat');w.refresh_health(fresh=True)
    pump(w,lambda:'로컬 모델이 없습니다' in w.chat_state.get())
    assert w.chat_status.action.winfo_ismapped(),'and it offers the screen that fixes it'


def test_installed_but_invisible_points_at_the_restart_not_the_download(ui):
    """The models are already there; "모델 화면 열기" to download another one is
    the one instruction that cannot help."""
    w,svc,backend=ui
    w.navigate('chat');pump(w)
    w.set_chat_state('Failed','설치된 모델 3개가 C:/Ollama/models 에 있는데 '
                     '실행 중인 Ollama 가 그 경로를 읽지 않습니다.')
    pump(w)
    action=w.chat_status.action
    assert action.winfo_ismapped()
    assert 'Ollama' in str(action.cget('text')),str(action.cget('text'))


def test_that_button_lands_on_the_screen_that_can_restart_it(ui):
    w,svc,backend=ui
    called=[]
    w.ensure_ollama=lambda:called.append('ollama')
    w.navigate('chat');pump(w)
    w.set_chat_state('Failed','실행 중인 Ollama 가 그 경로를 읽지 않습니다.')
    pump(w)
    w.chat_status.action.invoke();pump(w)
    assert w.current_page=='models'
    assert called==['ollama']


def test_tools_page_lists_tools_and_opens_translation(ui):
    # 간단하게: 목록에서 고르면 번역 화면이 열리고, 상태·진행률·시작 버튼이 있다.
    w,_,_=ui
    w.services.translator.local_models=lambda:['m:1']
    w.navigate('tools');pump(w)
    assert w.tool_hub.winfo_ismapped() and not w.tool_area.winfo_ismapped()
    w.open_tool('translate');pump(w)
    assert w.tool_area.winfo_ismapped() and w.translation_start_button.winfo_ismapped()
    assert w.translation_status_label.winfo_ismapped()
    # 진행 막대는 번역을 시작해야 나타나고, 고급 설정은 접혀 있다.
    assert not w.translation_progress_bar.winfo_ismapped() and not w.translation_advanced.winfo_ismapped()
    w.show_tool_hub();pump(w)
    assert w.tool_hub.winfo_ismapped()


def test_translation_needs_only_a_path_and_writes_next_to_it(ui, tmp_path):
    # 간단하게: 모델은 자동 선택, 경로만 고르면 시작 버튼이 켜지고 결과 위치가 원본 옆으로 표시된다.
    w,_,_=ui
    w.services.translator.local_models=lambda:['qwen2.5-coder:7b','gemma4:12b']
    w.navigate('tools');w.open_tool('translate')
    pump(w,lambda:w.translation_model.get()=='gemma4:12b')
    assert str(w.translation_start_button['state'])=='disabled'
    folder=tmp_path/'novel';folder.mkdir()
    w.translation_path.set(str(folder));pump(w)
    assert str(w.translation_start_button['state'])=='normal'
    assert '"novel.ko"' in w.translation_destination.cget('text')


def test_translation_choices_are_remembered(ui):
    # 간단하게: 모델·언어를 바꾸면 저장되고, 다음에 열 때 그대로 채워진다.
    w,svc,_=ui
    w.services.translator.local_models=lambda:['gemma4:12b','qwen3:8b']
    w.navigate('tools');w.open_tool('translate')
    pump(w,lambda:w.translation_model.get()=='gemma4:12b')
    w.translation_model.set('qwen3:8b');w.translation_language.set('English')
    pump(w,lambda:svc.settings.translation_preferences().get('model')=='qwen3:8b',timeout=4)
    assert svc.settings.translation_preferences()['target']=='English'


def test_a_failing_error_message_does_not_stop_the_window(ui):
    w,svc,backend=ui
    def broken(*_):raise RuntimeError('cannot draw')
    w.runner.submit('broken',lambda:1,broken,broken,mutate=False)
    pump(w,lambda:not w.runner.busy('broken'))
    seen=[]
    w.runner.submit('next',lambda:2,seen.append,broken,mutate=False)
    pump(w,lambda:bool(seen))
    assert seen==[2]
