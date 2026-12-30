"""One persistent desktop shell. Every runtime operation goes through services."""
from __future__ import annotations
import json
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, font as tkfont
from types import SimpleNamespace
import webbrowser
from core.projects.model import Project
from core.urls import local_url
from .specs import SPECS, LABELS, navigation_groups, nav_style
from .tasks import TaskRunner
from core.window_size import ACTIVITY_LINES, activity_lines
from .widgets import (opening_geometry, set_text, set_status, theme,
                      wrap_to_parent, show_steps)
from .themes import themed
from .attention import request_attention
from . import views
from .translation_controller import TranslationController
from .subtitle_controller import SubtitleController
from .speech_models_controller import SpeechModelsController
from .tools_view import ToolsController
from .models_view import (ModelAccordion, CatalogColumns, CatalogMatrix, MatrixCell, OptionsRow,
                          model_display_name, catalog_view_key)
from .model_groups import group_catalog, search_text, matches_filter
from services.models.advisor import DEFAULT_CONTEXT as DEFAULT_GPU_CONTEXT
from .widgets import ScrollArea
from core.progress import Snapshot, StageTracker
from .job_stages import model_plan


class DesktopWindow(TranslationController, SubtitleController, SpeechModelsController, ToolsController):
    def __init__(self, app, services, *, root=None, start_polling=True):
        self.app, self.spec, self.services = app, SPECS[app], services
        self.root = root if root is not None else tk.Tk()
        appearance_error = None
        try:
            appearance = services.settings.theme()
        except (OSError, ValueError) as exc:
            appearance, appearance_error = 'light', str(exc)
        self.theme = theme(self.root, appearance)
        self.theme_choice = tk.StringVar(master=self.root, value=appearance)
        self._appearance_generation = 0
        self._appearance_error = None
        self.root.title(self.spec.title)
        # Fits a 1366x768 laptop with its title bar and taskbar; the static
        # pages scroll, so a smaller window loses no controls.
        self.root.minsize(880,560)
        self.root.geometry(opening_geometry(self.root))
        self.runner = TaskRunner()
        self.events = queue.Queue(maxsize=2048)
        self._unsubscribe = services.events.subscribe('*', self._enqueue)
        self.closing = False;self.closed = False;self._shutdown_started = False
        self._deferred_saves = {}      # 이름 → (after id, 저장 함수): 모아서 늦게 저장할 설정
        self._polling = start_polling;self._polling_before_close = self._polling;self._ticks = 0
        # 타이머 횟수가 아니라 실제 경과 시간으로 예약합니다. 유휴 시 타이머를
        # 느리게 해도 상태 점검 간격이 의도치 않게 늘어나지 않습니다.
        self._next_health_at = 0.0
        self._next_files_at = 0.0
        self._next_theme_at = time.monotonic() + 60.0
        self.pages = {};self.page_scrolls = {};self.hosts = {};self.presenters = {};self.nav = {}
        self._model_records = {};self._projects = {};self.project_boxes = []
        self._stack_rows = {};self._catalog = None;self.choice_vars = {}
        self.model_pickers = []; self._model_guide = None
        self._gpu_advisor_snapshot = None; self._gpu_inspected_model = None
        self._model_confirm_signature = None
        self._accounts = {}
        self.current_page = None
        self.agent_panel = None;self.agent_session = None
        self._chat_progress = [];self._chat_starting = False
        self._setup_cancel = threading.Event()
        self._activity_setup_temporary = False
        self.chat_state = tk.StringVar(master=self.root,
            value='준비 안 됨 · [Chat 시작]을 누르면 Network → Ollama → AnythingLLM 순으로 확인합니다.')
        self.agent_state = tk.StringVar(master=self.root,
            value='준비 안 됨 · [Agent 시작]을 누르면 프로필과 모델을 고른 뒤 실행 환경을 준비합니다.')
        self.session_mode = tk.StringVar(master=self.root,value='inherit')
        self.project_id = tk.StringVar(master=self.root,value='(none)')
        self.message = tk.StringVar(master=self.root,value='Ready')
        self.health = tk.StringVar(master=self.root,value='Ollama ?    Docker ?    Chat ?    Search ?')
        self._build()
        self.load_projects()
        self.navigate(self.spec.primary)
        self.refresh_installed_summary()
        self.theme.refresh()
        if appearance_error:
            self.log('Theme preference could not be loaded: ' + appearance_error)
        self.root.bind('<FocusIn>', self._appearance_focus, add='+')
        self.root.protocol('WM_DELETE_WINDOW', self.request_close)
        self._timer = self.root.after(50, self._tick)
        if start_polling:
            self.recover_records()

    def _build(self):
        outer=ttk.Frame(self.root);outer.pack(fill='both',expand=True)
        sidebar=ttk.Frame(outer,style='Sidebar.TFrame',width=198)
        sidebar.pack(side='left',fill='y')
        sidebar.pack_propagate(False)

        # Fixed inventory summary below a scrollable navigation column.
        # The navigation may grow when "더보기" is expanded or Windows DPI
        # increases; no navigation button should be clipped off-window.
        if 'models' in self.spec.pages:
            self.sidebar_models=ttk.Frame(sidebar,style='Sidebar.TFrame',
                                          padding=(8,4))
            self.sidebar_models.pack(side='bottom',fill='x')
            self.sidebar_models_expanded=False
            heading=ttk.Frame(self.sidebar_models,style='Sidebar.TFrame')
            heading.pack(fill='x')
            ttk.Label(heading,text='설치 모델',style='Sidebar.TLabel',
                      font=('Segoe UI',9,'bold')).pack(side='left')
            ttk.Button(heading,text='↻',width=2,
                       command=self.refresh_installed_summary).pack(side='right')
            self.sidebar_models_toggle=ttk.Button(
                heading,text='목록 ▸',command=self.toggle_sidebar_models)
            self.sidebar_models_toggle.pack(side='right')
            self.sidebar_model_count=tk.StringVar(master=self.root,value='조회 전')
            ttk.Label(self.sidebar_models,textvariable=self.sidebar_model_count,
                      style='Sidebar.TLabel').pack(anchor='w',pady=(3,5))
            self.sidebar_model_scroll=ScrollArea(self.sidebar_models)
            self.sidebar_model_scroll.frame.pack_forget()
            self.sidebar_model_body=self.sidebar_model_scroll.body
            ttk.Label(self.sidebar_model_body,text='모델 목록을 읽는 중...',
                      style='Muted.TLabel',wraplength=160).pack(anchor='w')

        ttk.Label(sidebar,text='Local data stays local',style='Sidebar.TLabel',
                  justify='left',font=('Segoe UI',9)).pack(
                      side='bottom',anchor='w',padx=9,pady=5)
        self.nav_scroll=ScrollArea(sidebar)
        nav_body=self.nav_scroll.body
        self.nav_scroll.frame.configure(style='Sidebar.TFrame')
        nav_body.configure(style='Sidebar.TFrame')
        themed(self.nav_scroll.canvas,background='sidebar')

        ttk.Label(nav_body,text='LOCAL AI',style='Brand.TLabel').pack(
            anchor='w',padx=15,pady=(10,2))
        ttk.Label(nav_body,text=self.spec.title.replace('LocalAI ',''),
                  style='Sidebar.TLabel').pack(
                      anchor='w',padx=16,pady=(0,7))
        captions={'WORK':'주요 작업','MANAGE':'모델 · 설치','GENERAL':'환경 · 설정'}
        self.advanced_nav_frame=None
        self.advanced_nav_visible=False
        for group,keys in navigation_groups(self.app):
            ttk.Label(nav_body,text=captions[group],style='Sidebar.TLabel',
                      font=('Segoe UI',9,'bold')).pack(
                          anchor='w',padx=16,pady=(3,2))
            for key in keys:
                if group=='GENERAL' and key!='home':
                    if self.advanced_nav_frame is None:
                        self.advanced_nav_toggle=ttk.Button(
                            nav_body,text='더보기 ▸',style='Nav.TButton',
                            command=self.toggle_advanced_navigation)
                        self.advanced_nav_toggle.pack(fill='x',padx=8,pady=1)
                        self.advanced_nav_frame=ttk.Frame(
                            nav_body,style='Sidebar.TFrame')
                    host=self.advanced_nav_frame
                else:
                    host=nav_body
                widget=ttk.Button(host,text=LABELS[key],style=nav_style(key),
                                  command=lambda k=key:self.navigate(k))
                widget.pack(fill='x',padx=8,pady=1)
                self.nav[key]=widget
            ttk.Separator(nav_body).pack(fill='x',padx=13,pady=(4,2))
        self.nav_scroll.bind_content()
        ttk.Separator(outer,orient='vertical').pack(side='left',fill='y')
        content=ttk.Frame(outer);content.pack(fill='both',expand=True)
        header=ttk.Frame(content,padding=(15,9));header.pack(fill='x')
        ttk.Label(header,text=self.spec.title,style='Section.TLabel').pack(side='left')
        ttk.Label(header,textvariable=self.health,style='Muted.TLabel').pack(side='right')
        ttk.Separator(content).pack(fill='x')
        footer=ttk.Frame(content,padding=(12,5));footer.pack(side='bottom',fill='x')
        # The toggle sits with the status line, not above the log, so the log's
        # own height is never what you have to click through to get it back.
        self.activity_button=ttk.Button(footer,width=12,command=self.toggle_activity)
        self.activity_button.pack(side='right',padx=(12,0))
        self.message_label=ttk.Label(footer,textvariable=self.message,style='Muted.TLabel',wraplength=900)
        self.message_label.pack(anchor='w',side='left',fill='x',expand=True)
        wrap_to_parent(self.message_label,inset=180)
        # Keep operational progress visible. The previous 3-line Text widget hid
        # useful Chat/Agent startup stages behind periodic health task messages.
        # Eight lines is a quarter of the window at its own minimum size, though,
        # so it can be folded away and the choice is remembered.
        self.activity=themed(scrolledtext.ScrolledText(content,height=ACTIVITY_LINES[1],relief='flat',
                              font=('Consolas',9),padx=14,pady=8,state='disabled',wrap='word'),
                              background='surface',foreground='muted',highlightbackground='border',highlightcolor='chat',
                              selectbackground='selected',selectforeground='fg')
        # 끝난 작업은 진행 줄들 사이에서 바로 찾을 수 있게 굵은 성공색으로 남긴다.
        self.activity.tag_configure('success',font=('Consolas',9,'bold'))
        self.theme.tag_colors(self.activity,alert='danger',success='success')
        try:self._activity_visible=self.services.settings.activity_visible()
        except (OSError,ValueError):self._activity_visible=False
        self._apply_activity_visibility()
        self.page_area=ttk.Frame(content);self.page_area.pack(fill='both',expand=True)
        self._apply_activity_visibility()
        # Eight lines is a fifth of a desktop window and a third of a laptop
        # one. Left fixed, the log took so much of a 1366x768 screen that the
        # model list below it had four pixels to show twenty-five models in.
        self.root.bind('<Configure>',self._fit_activity,add='+')
        self._fit_activity()
        self.page_area.columnconfigure(0,weight=1);self.page_area.rowconfigure(0,weight=1)
        for key in self.spec.pages:
            page=views.build(self.page_area,key,self);page.grid(row=0,column=0,sticky='nsew');self.pages[key]=page

    def _apply_activity_visibility(self):
        if self._activity_visible:
            # `before` matters: pack serves its children in order, and the page
            # area claims the remaining space with expand=True. Re-packed after
            # it, the log came back with nothing left to occupy and stayed
            # invisible - folding it was a one-way door.
            options={'side':'bottom','fill':'x','padx':14,'pady':(3,0)}
            if getattr(self,'page_area',None) is not None:options['before']=self.page_area
            self.activity.pack(**options)
        elif self.activity.winfo_ismapped():
            self.activity.pack_forget()
        self.activity_button.configure(text='기록 접기' if self._activity_visible else '기록 펼치기')

    def _set_advanced_navigation(self, shown):
        frame=getattr(self,'advanced_nav_frame',None)
        if frame is None or self.advanced_nav_visible == bool(shown):
            return
        self.advanced_nav_visible=bool(shown)
        if shown:
            frame.pack(after=self.advanced_nav_toggle,fill='x')
        else:
            frame.pack_forget()
        self.advanced_nav_toggle.configure(
            text='더보기 ▾' if shown else '더보기 ▸')
        self.nav_scroll.bind_content()
        if shown:
            # Make the newly revealed settings reachable even at 880x560.
            self.root.after_idle(lambda: self.nav_scroll.canvas.yview_moveto(1.0))
        else:
            self.root.after_idle(lambda: self.nav_scroll.canvas.yview_moveto(0.0))

    def toggle_advanced_navigation(self):
        self._set_advanced_navigation(not self.advanced_nav_visible)

    def toggle_sidebar_models(self):
        """The inventory summary stays visible, while the long list is optional."""
        if not hasattr(self, 'sidebar_model_scroll'):
            return
        self.sidebar_models_expanded = not self.sidebar_models_expanded
        if self.sidebar_models_expanded:
            self.sidebar_models.pack_configure(fill='both', expand=True)
            self.sidebar_model_scroll.frame.pack(fill='both', expand=True)
            self.sidebar_models_toggle.configure(text='목록 ▾')
            self.sidebar_model_scroll.bind_content()
        else:
            self.sidebar_model_scroll.frame.pack_forget()
            self.sidebar_models.pack_configure(fill='x', expand=False)
            self.sidebar_models_toggle.configure(text='목록 ▸')

    def _fit_activity(self,event=None):
        """Keep the log to its share of the window, in whole lines."""
        if event is not None and getattr(event,'widget',None) is not self.root:
            return
        height=self.root.winfo_height()
        if height<=1:
            return
        wanted=activity_lines(height)
        if int(self.activity.cget('height'))!=wanted:
            self.activity.configure(height=wanted)

    def toggle_activity(self):
        # An explicit choice wins over any temporary Setup log expansion.
        self._activity_setup_temporary=False
        self._activity_visible=not self._activity_visible
        self._apply_activity_visibility()
        self.runner.submit('activity.save',
            lambda:self.services.settings.set_activity_visible(self._activity_visible),
            lambda _:None,lambda exc:self.log('Activity log: '+str(exc),level='error'),mutate=False)

    def navigate(self,key):
        if key=='projects':
            self.show_project_links()
            return
        if key not in self.pages: return
        if key!='setup' and self._activity_setup_temporary:
            self._activity_setup_temporary=False
            self._activity_visible=False
            self._apply_activity_visibility()
        if key in ('network','system','settings'):
            self._set_advanced_navigation(True)
        self.pages[key].tkraise();self.current_page=key
        for name,button in self.nav.items():
            button.configure(style=nav_style(name,name==key))
        if key in ('chat','agent'):self.load_projects()
        if key=='settings':self.load_settings();self.sync_theme()
        if key=='setup' and hasattr(self,'accounts_tree'):self.load_accounts()
        if key=='models' and self._catalog is None:
            self.load_models_screen()
        if key=='models':
            self.refresh_installed_summary()
            self.refresh_external_store_settings()

    def _enqueue(self,event):
        try:self.events.put_nowait(event)
        except queue.Full:
            # Progress history is bounded; approval decisions never travel here.
            try:self.events.get_nowait()
            except queue.Empty:pass
            try:self.events.put_nowait(event)
            except queue.Full:pass

    def log(self,text,*,level='info'):
        # A failure used to look exactly like progress on the same muted line,
        # and so did a finished job: level='success' marks the end of something
        # the user started, in the log, on the status line, and - when the
        # window is behind another one - on the taskbar.
        text=str(text)
        if level=='success':text='✔ '+text
        self.message.set(text[:90] + ('…' if len(text)>90 else ''))
        self.message_label.configure(style={'error':'Alert.TLabel','success':'Success.TLabel'}
                                     .get(level,'Muted.TLabel'))
        self.activity.configure(state='normal')
        start=self.activity.index('end-1c')
        self.activity.insert('end',text+'\n')
        if level=='error':self.activity.tag_add('alert',start,'end-1c')
        elif level=='success':self.activity.tag_add('success',start,'end-1c')
        if int(self.activity.index('end-1c').split('.')[0])>400:
            self.activity.delete('1.0','101.0')
        self.activity.see('end');self.activity.configure(state='disabled')
        if level=='success':request_attention(self.root)

    def _handle_event(self,event):
        data=event.payload
        if event.topic=='runtime.progress' and data.get('service')=='translator':
            # 작업이 끝난 뒤 늦게 처리된 진행 이벤트가 완료/실패 표시를 덮어쓰지 않게 한다.
            if hasattr(self,'translation_status') and self.runner.busy('tools.translate'):
                if data.get('message'):
                    self.translation_say('Working',str(data['message']))
                steps=Snapshot.of(data.get('steps'))
                if steps is not None:          # 여러 단계 작업: 단계 번호·이름과 전체 %
                    self.show_translation_steps(steps,data.get('eta') or '')
                elif isinstance(data.get('total'),int):
                    self.set_translation_progress(data.get('done') or 0,data['total'],data.get('eta') or '')
                elif data.get('phase'):         # 마무리 단계: 막대는 그대로 두고 옆에 단계 이름
                    self.translation_progress_label.configure(text=str(data['phase']))
            return
        if event.topic=='runtime.progress' and data.get('service')=='subtitles':
            if hasattr(self,'subtitle_status'):
                self.subtitle_progress_event(data)
            return
        if event.topic=='runtime.progress' and data.get('service')=='glossary-review':
            self.glossary_review_progress(data)
            return
        if event.topic=='runtime.progress' and data.get('service')=='speech-models':
            self.speech_progress_event(data)
            return
        if event.topic.startswith('agent.') and self.agent_session is not None:
            if data.get('session')!=self.agent_session.id:return
            if self.agent_panel is not None:
                if event.topic=='agent.event':self.agent_panel.append_message(data.get('level','system'),data.get('message',''))
                if event.topic=='agent.stream':self.agent_panel.append_stream(data.get('level','stdout'),data.get('text',''))
                if event.topic=='agent.rejected':self.agent_panel.restore_input(data.get('text',''))
                if event.topic=='agent.ready':
                    (self.agent_panel.enable_send if data.get('ready') else self.agent_panel.disable_send)()
                    self.agent_panel.set_current_model(data.get('model',''))
        text=data.get('message') or data.get('detail') or data.get('status')
        # Network, Ollama and search progress belongs on the Chat page too while
        # Chat is starting. Filtering on service=='chat' meant the readiness box
        # sat on "[1/5] Network preparation" for the entire ninety seconds that
        # Docker Desktop was booting, with the explanation in the activity log.
        service=data.get('service')
        if event.topic=='runtime.progress' and service=='models' and data.get('stage'):
            self.model_stage_event(data)
            return
        if event.topic=='runtime.progress' and service=='models' and data.get('status'):
            self.update_model_transfer(data)
            # Ollama streams pull progress several times a second. Every chunk
            # went into the activity log, burying everything else; only a new
            # step or another tenth of a layer is worth a line there.
            line=self.model_transfer_line(data)
            if line:self.log('models: '+line)
            return
        if text and event.topic=='runtime.progress' and service=='setup' and hasattr(self,'setup_status'):
            self.setup_status.set('진행 중 · '+str(text)[:170])
        if text and event.topic=='runtime.progress' and (
                service=='chat' or self._chat_starting):
            label=str(text) if service in (None,'chat') else str(service)+': '+str(text)
            if self._chat_starting:self.set_chat_state('Working','준비 중 · '+label[:150])
            self._chat_progress.append(label)
            self._chat_progress = self._chat_progress[-12:]
            if hasattr(self, 'chat_text') and not self.services.chat.started:
                set_text(
                    self.chat_text,
                    'Chat 준비 중...\n\n' + '\n'.join(self._chat_progress),
                )
        if text:self.log(event.topic+': '+str(text),
                         level='error' if event.topic=='runtime.error' else 'info')

    def model_transfer_line(self,data):
        """One activity line per pull step / 10% of a layer, else None."""
        model=str(data.get('model') or '')
        status=str(data.get('status') or '')
        total=data.get('total');completed=data.get('completed')
        tenth=None
        if isinstance(total,(int,float)) and total>0 and isinstance(completed,(int,float)):
            tenth=int(max(0.0,min(1.0,float(completed)/float(total)))*10)
        key=(model,status)
        last=getattr(self,'_model_transfer_last',None)
        if last is not None and last[0]==key and last[1]==tenth:
            return None
        if last is not None and last[0]==key and tenth is not None and last[1] is not None and tenth<last[1]:
            return None
        self._model_transfer_last=(key,tenth)
        parts=[model,status]
        if tenth is not None:
            parts.append('%d%%' % (tenth*10))
            parts.append(f"{float(completed)/(1024**3):.1f}/{float(total)/(1024**3):.1f} GB")
        return ' · '.join(p for p in parts if p)

    def show_model_steps(self,snapshot,extra=''):
        """모델 적용의 단계('2/3 단계 · 모델 받기')와 전체 %를 진행 줄에 그린다."""
        if not hasattr(self,'model_progress_text'):
            return
        self.model_progress.configure(value=100.0*snapshot.overall)
        text=show_steps(self.model_stage_badge,snapshot)
        self.model_progress_text.set(' · '.join(part for part in (text,extra) if part)[:180])

    def model_stage_event(self,data):
        """(Tk 스레드) 모델 적용 작업이 단계·대상을 바꿨다. 받기 진행 이벤트와 같은 순서로 처리된다."""
        steps=getattr(self,'_model_steps',None)
        if steps is None:
            return
        stage=str(data.get('stage'))
        item,items=data.get('item') or 0,data.get('items') or 0
        detail=str(data.get('model') or '')
        if stage=='install' and items:
            steps.item(item,items)
            snap=steps.report('install',0.0,detail)
        elif items:
            snap=steps.report(stage,(item-1)/items,('%d/%d · %s'%(item,items,detail)) if detail else '')
        else:
            snap=steps.report(stage,None,detail)
        self.show_model_steps(snap)

    def update_model_transfer(self,data):
        """Render Ollama pull progress inside the existing Models page."""
        if not hasattr(self,'model_progress_text'):
            return
        model=str(data.get('model') or '')
        status=str(data.get('status') or '받는 중')
        total=data.get('total')
        completed=data.get('completed')
        percent=None
        if isinstance(total,(int,float)) and total>0 and isinstance(completed,(int,float)):
            percent=max(0.0,min(100.0,float(completed)*100.0/float(total)))
            self.model_progress.configure(value=percent)
            amount=f"{float(completed)/(1024**3):.1f}/{float(total)/(1024**3):.1f} GB"
        else:
            amount=''
            if status.lower()=='success':
                self.model_progress.configure(value=100)
            elif status.lower() in ('pulling manifest','받는 중','삭제 중'):
                self.model_progress.configure(value=0)
        digest=str(data.get('digest') or '')
        layer=(' · '+digest[:18]) if digest else ''
        pct=(f" · {percent:.1f}%" if percent is not None else '')
        steps=getattr(self,'_model_steps',None)
        if steps is not None:
            # 적용 중: 막대는 전체 진행률, 설명에는 지금 받는 층의 %와 크기
            key='remove' if status=='삭제 중' else 'install'
            snap=steps.report(key,percent/100.0 if percent is not None and key=='install' else None,model)
            # 한 줄에 다 보이게: 층 이름(digest)은 빼고 받는 비율·크기만(없으면 상태 글)
            self.show_model_steps(snap,' · '.join(p for p in (pct.strip(' ·'),amount) if p) or status)
            return
        parts=[p for p in (model,status+layer,pct.strip(' ·'),amount) if p]
        self.model_progress_text.set(' · '.join(parts)[:180])

    def run_task(self,key,fn,done=None,*,mutate=True,announce=True,error=None,long=False):
        if self.closing:return False
        def finish(value):
            if done and not self.closing:done(value)
            # Changes the user asked for end in the success colour; background
            # reads (mutate=False) keep the quiet line.
            if announce:self.log(key+' completed',level='success' if mutate else 'info')
        def failed(exc):
            self.log(key+': '+str(exc),level='error')
            if error is not None and not self.closing:error(exc)
        ok=self.runner.submit(key,fn,finish,failed,mutate=mutate and not long,long=long)
        if ok and announce:self.log(key+' ...')
        if ok and mutate:
            # Changes run one at a time. Queued behind another one - possibly
            # waiting on a click somewhere - this looked exactly like a hang.
            ahead=self.runner.mutations_ahead(key)
            if ahead:
                self.log(key+' 대기 중 · 앞선 작업('+', '.join(ahead)+')이 끝나면 시작합니다. '
                         '그 작업이 화면에서 [확인]을 기다리고 있을 수 있습니다.')
        return ok

    def current_project(self):
        identifier = self.project_id.get()
        if identifier == '(none)':return None
        project = self.services.projects.get(identifier)
        if project is None:raise RuntimeError('Selected Project no longer exists. Select a Project again.')
        return project

    def selected_mode(self,app):
        explicit=self.session_mode.get()
        return self.services.resolve_mode(app,project=self.current_project(),
            session=None if explicit=='inherit' else explicit).value

    def load_projects(self):
        try:
            self._projects={p.id:p for p in self.services.projects.list()}
            for box in self.project_boxes:
                box.configure(values=('(none)',*self._projects))
            if self.project_id.get() not in self._projects:self.project_id.set('(none)')
        except Exception as exc:self.log('Project registry: '+str(exc),level='error')

    def project_selected(self):
        try:project=self.current_project()
        except Exception as exc:self.log('Project registry: '+str(exc),level='error');return
        if not hasattr(self,'project_fields'):return
        data=project.to_dict() if project else {}
        for key,var in self.project_fields.items():
            var.set(data.get(key) or ('inherit' if key=='network_mode' else ''))

    def show_project_links(self):
        if 'chat' in self.pages:
            self.navigate('chat')
            self.chat_tabs.select(self.chat_links_page)
        elif 'agent' in self.pages:
            self.navigate('agent')
            self.agent_tabs.select(self.agent_links_page)
        self.load_projects()
        self.project_selected()

    def new_project_link(self):
        self.project_id.set('(none)')
        self.project_selected()

    def manage_chat_projects(self):
        # Workspace creation is owned by AnythingLLM, not the LocalAI registry.
        self.start_chat(open_when_ready=True)

    def save_project(self):
        data={k:v.get().strip() for k,v in self.project_fields.items()}
        data['network_mode']=None if data['network_mode']=='inherit' else data['network_mode']
        try:project=Project(**data)
        except (TypeError,ValueError) as exc:self.log(str(exc),level='error');return
        def saved(_):
            self.load_projects();self.project_id.set(project.id);self.project_selected()
        self.run_task('project.save',lambda:self.services.projects.save(project),saved)

    def delete_project(self):
        identifier=self.project_fields['id'].get().strip()
        if identifier not in self._projects:return
        if not messagebox.askyesno('Project', 'Delete this linkage only? Workspace files remain unchanged.',parent=self.root):return
        self.run_task('project.delete',lambda:self.services.projects.delete(identifier),lambda _:(self.load_projects(),self.project_selected()))

    def _appearance_focus(self, event):
        if event.widget is self.root:
            self.sync_theme()

    def sync_theme(self):
        if self.closing or self.runner.busy('appearance.save') or self.runner.busy('appearance.sync'):
            return
        generation = self._appearance_generation
        def done(value):
            if self.closing or generation != self._appearance_generation:
                return
            if value != self.theme.name:
                self.theme.apply(value)
            self.theme_choice.set(value)
            self._appearance_error = None
        def failed(exc):
            if self.closing or generation != self._appearance_generation:
                return
            if str(exc) != self._appearance_error:
                self.log('Theme preference: ' + str(exc))
                self._appearance_error = str(exc)
        self.runner.submit('appearance.sync',self.services.settings.theme,done,failed,mutate=False)

    def save_theme(self):
        if self.closing or self.runner.busy('appearance.save'):
            self.theme_choice.set(self.theme.name)
            return
        value = self.theme_choice.get()
        self._appearance_generation += 1
        for button in self.theme_buttons:
            button.state(['disabled'])
        def unlock():
            for button in self.theme_buttons:
                button.state(['!disabled'])
        def done(_):
            if not self.closing:
                self.theme.apply(value)
                self.theme_choice.set(value)
                self.log('Theme saved: ' + value)
            unlock()
        def failed(exc):
            self.theme_choice.set(self.theme.name)
            self.log('Theme could not be saved: ' + str(exc))
            unlock()
        # Appearance writes do not wait behind a long-running Agent/installation
        # task; JsonStore still serializes all writes with its OS-backed lock.
        self.runner.submit('appearance.save',lambda:self.services.settings.set_theme(value),done,failed,mutate=False)

    def load_settings(self):
        scope=self.settings_scope.get()
        try:self.settings_mode.set(self.services.resolve_mode(None if scope=='global' else scope).value)
        except Exception as exc:self.log('Settings: '+str(exc),level='error')

    def save_settings(self):
        scope,mode=self.settings_scope.get(),self.settings_mode.get()
        self.run_task('settings.save',lambda:self.services.settings.set_network_mode(mode,
            app=None if scope=='global' else scope))

    def start_chat(self, *, open_when_ready=False):
        if self.services.chat.started:self.open_chat();return
        try:project=self.current_project();mode=self.selected_mode('chat')
        except Exception as exc:self.log(str(exc),level='error');return
        model=project.chat_model if project else ''
        # Tk variables are read on the UI thread, not inside the worker.
        with_search=bool(self.chat_search.get()) if hasattr(self, 'chat_search') else False
        self._chat_progress = ['요청 접수 · Network → Ollama → AnythingLLM → model 연결 순으로 확인합니다.']
        # Events are drained on the Tk timer, so they can arrive after the worker
        # has already finished. A flag the worker does not race decides whether
        # they still belong on the Chat readiness box.
        self._chat_starting = True
        self.set_chat_state('Working','준비 중 · 진행 상황은 아래에 그대로 나옵니다. 창은 계속 쓸 수 있습니다.')
        set_text(self.chat_text,'Chat 준비 시작\n\n'+self._chat_progress[0])
        def work():
            try:
                return self.services.chat.start(mode,model=model,search=with_search,cancel=self.runner.cancel.is_set)
            except Exception as exc:
                self.services.events.emit('runtime.progress',{
                    'service':'chat','message':'준비 실패: '+str(exc)})
                raise
        def ready(url):
            self._chat_starting = False
            active_model=self.services.chat.model or model or '(default)'
            self.set_chat_state('Ready','준비 완료 · [대화 화면 열기]를 누르세요 · 모델 '+active_model)
            set_text(self.chat_text,'Chat 연결 검증 완료\n\n'+str(url)+'\nNetwork: '+mode+
                '\nOllama model: '+active_model+
                '\nContainer → host Ollama → model: verified'+
                '\nWorkspace linkage: '+(project.anythingllm_workspace if project else '(none)')+
                '\n\nAnythingLLM에서 Chat, 파일, 문서, RAG를 사용할 수 있습니다.\n종료 시 세션 종료를 사용하세요.')
            if open_when_ready:self.open_chat()
        def failed(exc):
            # Keep the whole preparation trail on the page: the last line alone
            # never said which of the five steps actually stopped.
            self._chat_starting = False
            self.set_chat_state('Failed','준비 실패 · '+str(exc)[:150])
            if hasattr(self,'chat_text'):
                set_text(self.chat_text,'Chat 준비 실패\n\n'+'\n'.join(self._chat_progress)+
                    '\n\n'+str(exc))
        self.run_task('chat.start',work,ready,error=failed)

    #: Wording that identifies a cause the user can act on from here. Order
    #: matters: "the models are here and the server cannot see them" contains
    #: the word 모델 too, and sending that user to the download screen is the
    #: one instruction that cannot help them.
    STORE_UNREAD=('그 경로를 읽지 않습니다','그 경로를 읽고 있지 않습니다')
    MODELS_NEEDED=('로컬 Ollama 모델이 없습니다','설치된 로컬 모델이 없습니다','모델을 먼저')
    SETUP_NEEDED=('AnythingLLM is not installed','이미지가 없습니다','Setup / Repair',
                  '[설치 / 복구]')

    def state_action(self,text):
        """The button that belongs next to this message, if there is one.

        A message that says where to go is only half an instruction while the
        page offers no way to get there.
        """
        if any(hint in text for hint in self.STORE_UNREAD):
            return ('Ollama 다시 시작 →',self.fix_model_store)
        if any(hint in text for hint in self.MODELS_NEEDED):
            return ('모델 화면 열기 →',lambda:self.navigate('models'))
        if any(hint in text for hint in self.SETUP_NEEDED):
            return ('설치 / 복구 열기 →',lambda:self.navigate('setup'))
        return None

    def fix_model_store(self):
        """Take the user to the action that restarts Ollama on the right store.

        The models are installed; Ollama reads OLLAMA_MODELS only at startup,
        so they stay invisible until it is restarted. The Ollama action asks
        before ending a process the user did not ask us to end.
        """
        self.navigate('models')
        try:self.model_tabs.select(self.model_pages['stack'])
        except Exception:pass
        self.ensure_ollama()

    def set_chat_state(self,state,text):
        """One place decides how ready Chat looks, so the words, the colour and
        the open button can never disagree with each other."""
        label=getattr(self,'chat_status',None)
        if label is not None:set_status(label,state,text,self.state_action(text))
        button=getattr(self,'chat_open_button',None)
        if button is not None:
            ready=state=='Ready'
            button.configure(state='normal' if ready else 'disabled',
                             style='Chat.TButton' if ready else 'TButton',
                             text='대화 화면 열기 →' if ready else '대화 화면 열기')

    def set_agent_state(self,state,text):
        label=getattr(self,'agent_status',None)
        if label is not None:set_status(label,state,text,self.state_action(text))

    def open_chat(self):
        try:
            if self.services.chat.url:
                url=local_url(self.services.chat.url)
                if webbrowser.open(url) is False:
                    self.log('브라우저 자동 열기에 실패했습니다. 직접 여세요: '+url,level='error')
        except Exception as exc:self.log(str(exc),level='error')

    def presenter(self,key):
        if key not in self.presenters:
            proxy=SimpleNamespace(root=self.root,host=self.hosts[key],
                set_message=lambda message,level='info':self.services.events.emit('runtime.progress',{'message':str(message)}))
            self.presenters[key]=self.services.system.create_presenter(proxy)
        p=self.presenters[key]
        flag=getattr(p,'_action_cancel',None)
        if flag is not None:flag.clear()
        return p

    def start_agent(self):
        if self.services.agent.opened:
            self.log('An Agent is already active. Stop the session before opening another.');return
        try:p=self.presenter('agent');mode=self.selected_mode('interpreter');project=self.current_project()
        except Exception as exc:self.log(str(exc),level='error');return
        # Snapshot the requested optional services before starting the worker.
        with_search=bool(self.agent_search.get()) if hasattr(self, 'agent_search') else False
        self.set_agent_state('Working','준비 중 · 시작 설정을 고른 뒤 Ollama·Docker·네트워크를 준비합니다.')
        def ready(session):
            if session is None:
                # The wizard replaces this host with its own progress screen the
                # moment [시작] is pressed. A cancel or a rejected selection has
                # to take that screen back down, or the page keeps saying the
                # Agent is starting when nothing is.
                self.clear_agent_panel()
                self.set_agent_state('Waiting','취소됨 · [Agent 시작]으로 다시 시작할 수 있습니다.')
                return
            self.agent_session=session
            self.set_agent_state('Ready','준비 완료 · 아래 대화 패널에서 지시를 입력하세요 · 모델 '
                                 +str(session.metadata.get('model','')))
            def send(text):
                # The previous input is still being handed over: keep this one.
                if not self.run_task('agent.input',lambda:session.handle_input(text)):session.rejected(text)
            callbacks={'input':send,
                'stop':lambda:self.run_task('agent.stop_turn',session.stop),
                'restart':lambda:self.run_task('agent.restart',session.restart)}
            self.agent_panel=self.hosts['agent'].replace(lambda parent:
                self.services.system.create_agent_panel(parent,session.metadata,callbacks))
            # Old setup log panels were replaced by a session view, not reused.
            p._current_log_panel=None;p._current_log_done=None
            self.agent_panel.enable_send()
        self.run_task('agent.start',
            lambda:self.services.agent.open(p,mode,project=project,cancel=self.runner.cancel.is_set,search=with_search),
            ready,error=self._agent_failed)

    def _agent_failed(self,exc):
        self.clear_agent_panel()
        self.set_agent_state('Failed','준비 실패 · '+str(exc)[:150])

    def clear_agent_panel(self):
        self.agent_panel=None
        try:self.hosts['agent'].clear()
        except Exception as exc:self.log('Agent panel: '+str(exc),level='error')

    def stop_sessions(self):
        def stopped(ok):
            if not ok:raise RuntimeError('Shutdown was not verified; ownership is retained.')
            if self.agent_panel is not None:self.agent_panel.disable_send()
            self.agent_session=None
            self.set_chat_state('Waiting','세션을 종료했습니다 · [Chat 시작]으로 다시 준비할 수 있습니다.')
            self.set_agent_state('Waiting','세션을 종료했습니다 · [Agent 시작]으로 다시 준비할 수 있습니다.')
            self.refresh_health()
        self.run_task('sessions.stop',self.services.close,stopped)

    def refresh_models(self):
        def scan():
            self.services.models.refresh_index()
            index=self.services.models.inventory()
            # Reading the registry and the ACL belongs on the worker with the
            # rest of the scan, not on the Tk thread painting the result.
            index['sharing']=self.services.models.sharing()
            return index
        def display(index):
            self.model_tree.delete(*self.model_tree.get_children())
            self._model_records={}
            for model in index['models']:
                issue_count=sum(len(model.get(k,())) for k in ('missing_blobs','unavailable_blobs','size_mismatches'))
                values=(model['name'],*(f'{model[k]/1024**3:.3f}' for k in ('size_bytes','shared_bytes','exclusive_bytes')),
                    str(issue_count)+' issue(s)' if issue_count else 'observed')
                iid=self.model_tree.insert('','end',values=values);self._model_records[iid]=model
            totals=index['totals']
            store=self.services.models.storage()
            self.show_sharing(index.get('sharing'))
            self.refresh_external_store_settings()
            free=store['free_bytes']
            kind=(' · 모든 계정 공용' if store.get('shared')
                  else ' · 이 계정 전용' if store.get('per_user') else '')
            self.model_summary.set(
                f"{store['path']}{kind}\n"
                f"모델 {totals['models']}개 · 사용 {totals['size_bytes']/1024**3:.1f} GiB"
                + ('' if free is None else f" · 남은 공간 {free/1024**3:.1f} GiB")
                + f" · 전체 검사 완료={index['scan_complete']}")
            if index['errors']:set_text(self.model_details,json.dumps(index['errors'],ensure_ascii=False,indent=2))
        self.run_task('models.refresh',scan,display)

    def show_model_details(self):
        chosen=self.model_tree.selection()
        if chosen:set_text(self.model_details,json.dumps(self._model_records[chosen[0]],ensure_ascii=False,indent=2))

    # ── model screen: current stack ───────────────────────────────────────
    def refresh_stack(self):
        self.run_task('models.stack',self.services.models.current_stack,self.show_stack,mutate=False)

    def show_stack(self,stack):
        self._stack_rows={}
        self.stack_tree.delete(*self.stack_tree.get_children())
        for role in stack['roles']:
            fit=role.get('gpu_fit')
            gpu_marker=(' · GPU 추정 적합' if fit is True else
                        ' · GPU 부족 추정' if fit is False else '')
            iid=self.stack_tree.insert('','end',values=(
                role['label'],role['chosen'] or '(사다리 없음)',
                f"{role['need_gb']:.1f} GB"+gpu_marker,
                '있음' if role['on_disk'] else '없음'))
            self._stack_rows[iid]=role
        free=stack['free_gb']
        gpu=stack.get('gpu')
        gpu_note=(f" · VRAM 여유 {gpu['free_gib']:.1f} GiB"
                  f" (안전 여유 제외 {gpu['budget_gib']:.1f} GiB, 추정)"
                  if isinstance(gpu,dict) else ' · VRAM 정보 확인 불가')
        missing=sum(0 if role['on_disk'] else 1 for role in stack['roles'])
        self.stack_summary.set(
            ('여유 RAM 확인 불가' if free is None else f'여유 RAM {free:.1f} GiB')
            + gpu_note
            + f" · 역할 {len(stack['roles'])}개 × 상·중·하 3단계"
            + f" · 메모리 예산 {stack['budget_gb']:.0f} GB · "
            + ('모든 역할의 모델이 디스크에 있습니다.' if not missing
               else f'{missing}개 역할의 선택 모델이 디스크에 없습니다.'))

    def show_stack_detail(self):
        chosen=self.stack_tree.selection()
        if not chosen:return
        role=self._stack_rows.get(chosen[0])
        if role is None:return
        lines=[role['label']+'  ('+role['name']+')','',
               '지금 선택될 모델: '+(role['chosen'] or '(없음)'),'',
               '사다리 · 상/중/하 3단계, 각 단계의 기본 추천과 선택 후보:']
        last_tier=None
        for rung in role['ladder']:
            tier=rung.get('tier')
            if tier!=last_tier:
                last_tier=tier
                lines.append('')
                lines.append('  '+str(rung.get('level_label') or tier or '?')+' 단계')
            mark='O' if rung['on_disk'] else 'X'
            here=' <- 지금 선택' if rung['tag']==role['chosen'] else ''
            status='추천' if rung.get('is_primary') else '선택'
            lines.append(f"    [{mark}] [{status}] {rung['tag']}  (적재 {rung['need_gb']:.1f} GB){here}")
        lines+=['','[O] 설치됨 · [X] 미설치. 없는 후보는 실행 시 건너뜁니다.']
        set_text(self.stack_detail,'\n'.join(lines))

    # ── accounts (Setup page) ────────────────────────────────────────────
    def load_accounts(self):
        def show(overview):
            self._accounts=overview or {}
            tree=getattr(self,'accounts_tree',None)
            if tree is None:return
            tree.delete(*tree.get_children())
            if not self._accounts.get('available'):
                self.accounts_summary.set(str(self._accounts.get('reason') or '계정 정보를 읽지 못했습니다.'))
                self.sync_account_buttons();return
            for row in self._accounts.get('rows',()):
                name=row['name']+('  (나)' if row.get('me') else '')
                role='LocalAI 관리자' if row.get('admin') else '사용자'
                use='비활성 계정' if row.get('disabled') else ('허용' if row.get('allowed') else '허용 안 됨')
                tree.insert('', 'end', iid=row['sid'], values=(name,role,use,'있음' if row.get('records') else '없음'))
            access=self._accounts.get('access','everyone')
            self.accounts_access.set(access)
            mine='이 계정은 LocalAI 관리자입니다' if self._accounts.get('is_admin') else \
                 '이 계정은 관리자가 아니어서 보기만 할 수 있습니다'
            scope='모든 계정 사용' if access=='everyone' else '허용한 계정만 사용'
            self.accounts_summary.set('%s · 접근: %s · 계정 %d개' % (mine,scope,len(self._accounts.get('rows',()))))
            self.sync_account_buttons()
        self.run_task('accounts.load',self.services.setup.accounts_overview,show,mutate=False)

    def selected_account(self):
        tree=getattr(self,'accounts_tree',None)
        if tree is None:return None
        chosen=tree.selection()
        if not chosen:return None
        for row in (getattr(self,'_accounts',{}) or {}).get('rows',()):
            if row['sid']==chosen[0]:return row
        return None

    def sync_account_buttons(self):
        buttons=getattr(self,'account_buttons',None)
        if not buttons:return
        overview=getattr(self,'_accounts',{}) or {}
        admin=bool(overview.get('available') and overview.get('is_admin'))
        row=self.selected_account()
        wanted={
            'allow':admin and row is not None and not row.get('member') and not row.get('admin'),
            'deny':admin and row is not None and row.get('member'),
            'admin':admin and row is not None and not row.get('admin'),
            'unadmin':admin and row is not None and row.get('admin'),
            'delete':admin and row is not None and row.get('records') and not row.get('me'),
        }
        for key,b in buttons.items():
            b.state(['!disabled'] if wanted.get(key) else ['disabled'])
        for radio in getattr(self,'account_access_radios',()):
            radio.state(['!disabled'] if admin and overview.get('groups_ready') else ['disabled'])

    def confirm_account_delete(self,row):
        return messagebox.askyesno(
            '기록 삭제',
            '%s 계정의 LocalAI 기록(설정 · 대화 · 에이전트 기록 · 로그 · 작업 폴더)을 삭제합니다.\n\n'
            '내용은 그 계정의 Windows 키로 암호화되어 있어 관리자도 열어 볼 수 없고, '
            '삭제하면 되돌릴 수 없습니다. 계속할까요?' % row['name'],
            icon='warning',parent=self.root)

    def account_action(self,kind,value=None):
        row=self.selected_account()
        if row is None:
            self.log('계정을 먼저 선택하세요.');return
        if kind=='delete' and not self.confirm_account_delete(row):return
        def done(message):
            if message:self.log(str(message))
            self.load_accounts()
        self.run_task('accounts.'+kind,
                      lambda:self.services.setup.account_action(kind,sid=row['sid'],value=value),done)

    def set_account_access(self):
        mode=self.accounts_access.get()
        overview=getattr(self,'_accounts',{}) or {}
        if mode==overview.get('access'):return
        if mode=='members' and not messagebox.askyesno(
                '접근 제한',
                '허용한 계정과 LocalAI 관리자만 LocalAI를 쓸 수 있게 합니다. '
                '허용하지 않은 계정은 다음 실행부터 공용 프로그램과 모델에 접근할 수 없습니다. 계속할까요?',
                parent=self.root):
            self.accounts_access.set(overview.get('access','everyone'));return
        self.run_task('accounts.access',lambda:self.services.setup.account_action('access',value=mode),
                      lambda message:(self.log(str(message)),self.load_accounts()))

    def recover_records(self):
        """Seal Chat/Agent stores a crashed earlier session left readable."""
        recover=getattr(self.services,'recover_records',None)
        if not callable(recover):return
        def done(sealed):
            if sealed:self.log('이전 세션이 남긴 저장소를 이 계정 전용으로 잠갔습니다: '+', '.join(sealed))
        self.run_task('records.recover',recover,done,announce=False)

    def ensure_ollama(self):
        """Explicit managed-Ollama start/verify, reported in the activity log.

        This used to run the terminal launcher's action, which ends in
        ``pause()`` and waits for a [확인] click inside the Models page. On the
        one worker that runs every change, that wait held "models.apply"
        behind it with nothing on screen. Nothing here waits on a click: the
        result is logged, and the one question - restart Ollama on the right
        store - is asked on the UI thread afterwards.
        """
        def done(result):
            result=result or {}
            if not result.get('ready'):
                self.log('Ollama 시작/검증 실패: '+str(result.get('message') or ''),level='error')
                return
            if result.get('restart_needed') and self.confirm_store_restart(result):
                self.run_task('models.ollama.restart',self.services.setup.restart_ollama_for_store,
                              lambda value:self.log(str((value or {}).get('message') or ''),
                                                   level='info' if (value or {}).get('ok') else 'error'))
        self.run_task('models.ollama',self.services.setup.check_ollama,done)

    def confirm_store_restart(self,result):
        return messagebox.askyesno(
            'Ollama 다시 시작',
            '설치된 모델 %d개가 %s 에 있는데 실행 중인 Ollama 가 그 경로를 읽지 않습니다.\n\n'
            'Ollama 는 시작할 때만 OLLAMA_MODELS 를 읽으므로, 다시 시작해야 이 모델들이 보입니다.\n\n'
            '지금 실행 중인 Ollama 를 끄고 이 경로로 다시 시작할까요?\n'
            '(진행 중인 다른 작업이 있다면 함께 끊깁니다.)'
            % (int(result.get('on_disk') or 0),result.get('store') or ''),
            parent=self.root)

    # Read-only GPU advisor; never changes install checkboxes or starts Ollama.
    def refresh_gpu_advisor(self):
        if hasattr(self, 'gpu_hardware_line'):
            self.gpu_hardware_line.set('GPU / LLMfit 분석 중...')
        self.run_task('models.gpu.advisor',
                      self.services.models.gpu_advisor_snapshot,
                      self.show_gpu_advisor, mutate=False, announce=False)

    def show_gpu_advisor(self, snapshot):
        self._gpu_advisor_snapshot = snapshot
        self.update_gpu_advisor_view()

    def inspect_model(self, tag, *, reveal=True):
        self._gpu_inspected_model = str(tag)
        self.update_gpu_advisor_view()
        # A card's GPU button must show its answer even where the panel had
        # stepped aside for a narrow window. Ticking a checkbox only updates
        # the panel; it does not push it open.
        if reveal and hasattr(self, 'place_model_side') and not self.model_side_visible():
            self.model_side_pref = True
            self.place_model_side()

    def model_side_visible(self):
        side = getattr(self, 'model_side', None)
        return bool(side is not None and side.winfo_manager())

    def toggle_model_side(self):
        """Show or hide the GPU · extra-models panel beside the model table."""
        self.model_side_pref = not self.model_side_visible()
        self.place_model_side()

    def set_model_side_width(self, width, *, fit=True):
        """Resize the GPU panel. ``fit`` (dragging) keeps the stored width to
        what the window can show now; a saved width (``fit=False``) is kept
        as it was and only fitted when placed, so a smaller window at start
        does not shrink the user's choice for good."""
        from .models_view import side_width_for, SIDE_MIN_WIDTH
        outer = getattr(self, 'model_side_outer', None)
        self.model_side_user_sized = True
        self.model_side_width = (side_width_for(
            width, outer.winfo_width() if outer is not None else 0, user_sized=True)
            if fit else max(SIDE_MIN_WIDTH, int(width)))
        self.place_model_side()

    def gpu_context_tokens(self):
        from .models_view import GPU_CONTEXTS
        label = self.gpu_context.get() if hasattr(self, 'gpu_context') else ''
        return dict(GPU_CONTEXTS).get(label, DEFAULT_GPU_CONTEXT)

    def gpu_context_changed(self):
        self.update_gpu_advisor_view()
        self.save_models_view_preferences()

    def load_models_view_preferences(self):
        def apply(prefs):
            from .models_view import context_label
            if isinstance(prefs.get('side_width'), int):
                self.set_model_side_width(prefs['side_width'], fit=False)
            if isinstance(prefs.get('context'), int) and prefs['context'] > 0:
                self.gpu_context.set(context_label(prefs['context']))
                self.update_gpu_advisor_view()
        self.run_task('models.prefs', self.services.settings.models_view_preferences,
                      apply, mutate=False, announce=False)

    def save_models_view_preferences(self):
        """Remember panel width and context, once the user stops changing them."""
        pending = getattr(self, '_models_prefs_job', None)
        if pending:
            try: self.root.after_cancel(pending)
            except tk.TclError: pass
        def save():
            self._models_prefs_job = None
            values = {'side_width': int(self.model_side_width),
                      'context': int(self.gpu_context_tokens())}
            self.run_task('models.prefs.save',
                          lambda: self.services.settings.set_models_view_preferences(values),
                          lambda _result: None, mutate=False, announce=False)
        self._models_prefs_job = self.root.after(600, save)

    def update_gpu_advisor_view(self):
        if not hasattr(self, 'gpu_bars'):
            return
        from services.models.advisor import is_loaded, projection
        snapshot = self._gpu_advisor_snapshot or {}
        tag = self._gpu_inspected_model
        self.gpu_selected_model.set(
            '모델: ' + model_display_name(tag, limit=30) if tag
            else '모델 카드를 선택하세요')
        context = self.gpu_context_tokens()
        estimate = self._gpu_estimate(tag)
        self._update_gpu_card_notes()
        self.gpu_breakdown.set(self.gpu_breakdown_text(tag, estimate, context))
        same = is_loaded(snapshot, tag)
        values = projection(snapshot.get('gpu'), estimate, same_model_loaded=same)
        if not values['available']:
            self.gpu_hardware_line.set(values['reason'])
            for bar, variable in self.gpu_bars.values():
                bar.configure(value=0)
                variable.set('알 수 없음')
            # Without a GPU reading there is nothing to compare against, but the
            # model's own need is still worth stating.
            need = estimate.get('need_gib')
            if need:
                self.gpu_bars['model'][1].set(f'약 {need:.1f}GiB')
            self.gpu_fit_note.set('GPU 정보가 없어 기존 메모리 추정값을 유지합니다.')
            return
        total = values['total_gib']
        self.gpu_hardware_line.set(
            f"VRAM {total:.1f} GiB · 남음 {values['free_gib']:.1f} GiB"
            + (' · LLMfit 연결됨' if snapshot.get('llmfit_available') else ''))
        for key, amount, pct in (
            ('used', values['used_gib'], values['used_pct']),
            ('model', values['need_gib'], values['need_pct']),
            ('projected', values['projected_gib'], values['projected_pct']),
        ):
            bar, variable = self.gpu_bars[key]
            bar.configure(value=0 if pct is None else pct)
            variable.set(
                '알 수 없음' if amount is None else
                f"{amount:.1f}GiB · {amount/total*100:.0f}%"
                + (' ↑' if key == 'projected'
                   and values['overflow_gib'] > 0 else '')
            )
        if not tag:
            note = '모델 카드를 선택하면 해당 모델 하나만 예상합니다.'
        elif values['need_gib'] is None:
            if estimate.get('mode') in ('offload', 'cpu'):
                note = 'LLMfit: CPU/RAM 오프로딩 예상 · 전용 GPU 점유량은 별도 추정 불가'
            else:
                note = '이 모델은 GPU 메모리 요구량 추정 정보가 없습니다.'
        elif same:
            note = 'Ollama에 이미 적재된 모델: GPU 사용량을 중복 합산하지 않습니다.'
        else:
            origin = {'llmfit': 'LLMfit', 'gguf': 'GGUF 파일'}.get(estimate['source'], '카탈로그 근사')
            mode = estimate.get('mode')
            run = (' · GPU 실행' if mode == 'gpu' else
                   ' · CPU 오프로딩 가능' if mode in ('offload','cpu') else '')
            note = (f"{origin} · 안전 여유 제외 {values['budget_gib']:.1f} GiB"
                    + (' · GPU 적재 여유 있음' if values['over_capacity'] is False
                       else ' · GPU 여유 부족') + run)
            if not snapshot.get('loaded_known'):
                note += ' · Ollama 적재 상태 미확인'
        self.gpu_fit_note.set(note + '\n실제 점유량은 컨텍스트와 다른 앱 사용량에 따라 달라집니다.')

    def _gpu_estimate(self, tag):
        """The GPU panel's estimate for one model at the chosen context."""
        from services.models.advisor import estimate_for
        return estimate_for(self._gpu_advisor_snapshot, tag,
                            self.services.models.catalog_memory_gb(tag),
                            self.gpu_context_tokens())

    def _update_gpu_card_notes(self):
        """Put each model's share of this GPU before its card note ('GPU 65% · …')."""
        gpu = (self._gpu_advisor_snapshot or {}).get('gpu')
        for tag, notes in getattr(self, 'gpu_card_notes', {}).items():
            need = self._gpu_estimate(tag).get('need_gib') if gpu else None
            share = f"GPU {need / gpu['total_gib'] * 100:.0f}%" if need else ''
            for note, variable in notes:
                variable.set(' · '.join(filter(None, (share, note))))

    # Model pickers in the tools: classification table and GPU estimate.
    def refresh_model_guide(self):
        """One background read feeds every tool's model picker."""
        self.run_task('tools.models.guide', self.services.models.choice_guide,
                      self.show_model_guide, mutate=False, announce=False,
                      error=lambda _error: None)      # 이름만으로도 모델은 고를 수 있다

    def show_model_guide(self, guide):
        self._model_guide = guide
        for picker in self.model_pickers:
            picker.set_guide(guide)

    @staticmethod
    def gpu_breakdown_text(tag, estimate, context):
        """Where the selected model's figure comes from, in one or two lines."""
        from .models_view import context_label
        if not tag:
            return ''
        if estimate.get('source') == 'gguf':
            used = estimate.get('context') or context
            text = (f"가중치 {estimate['weights_gib']:.1f} + KV 캐시 {estimate['kv_gib']:.1f}"
                    f" ({context_label(used)}) + 실행 버퍼 {estimate['runtime_gib']:.1f} GiB"
                    ' · 설치된 GGUF 파일 기준')
            if estimate.get('max_context') and used < context:
                text += f" · 이 모델 최대 {context_label(estimate['max_context'])}"
            return text
        if estimate.get('source') == 'llmfit':
            return (f"LLMfit 추정 ({context_label(DEFAULT_GPU_CONTEXT)} 기준)"
                    ' · 받으면 파일 기준으로 컨텍스트별 계산')
        if estimate.get('need_gib') is not None:
            return '카탈로그 근사치 · 받으면 파일 기준으로 컨텍스트별 계산'
        return ''

    # ── model screen: catalog selection ──────────────────────────────────
    def refresh_installed_summary(self):
        """One bounded inventory scan updates the global sidebar and detail panel."""
        if not hasattr(self, 'sidebar_model_body'):
            return
        self.run_task('models.installed', self.services.models.installed_summary,
                      self.show_installed_summary, mutate=False, announce=False)

    def show_installed_summary(self, snapshot):
        models = snapshot.get('models', ())
        self._installed_snapshot = snapshot
        source = snapshot.get('source')
        partial = snapshot.get('on_disk_complete') is False
        if source == 'unknown':
            count_text = '설치 상태 확인 불가'
        else:
            count_text = f'{len(models)}개 · 공용 저장소 + 서버'
            if partial:
                count_text += ' · 일부 확인 실패'
        self.sidebar_model_count.set(count_text)
        for widget in self.sidebar_model_body.winfo_children():
            widget.destroy()
        if not models:
            note = ('모델 목록을 읽지 못했습니다. 서버와 저장소를 확인하세요.'
                    if source == 'unknown' else '확인된 설치 모델이 없습니다.')
            ttk.Label(self.sidebar_model_body,text=note,
                      style='Muted.TLabel',wraplength=175).pack(anchor='w')
        for model in models:
            tag = model['tag']
            label = model_display_name(tag, limit=24)
            ttk.Button(self.sidebar_model_body, text=label,
                       command=lambda t=tag:self.open_installed_model(t)).pack(
                           fill='x',pady=2)
            ttk.Label(self.sidebar_model_body,text=model['status'],
                      style='Muted.TLabel',wraplength=170).pack(
                          anchor='w',padx=3,pady=(0,4))
        self.sidebar_model_scroll.bind_content()
        # The right panel needs only uncurated models; never silently make a
        # server-only model an installation/removal candidate.
        self.show_uncatalogued_models(snapshot)

    def open_installed_model(self, tag):
        self.navigate('models')
        self.model_tabs.select(self.model_pages['choose'])
        self.inspect_model(tag)
        self.log('설치 모델: ' + tag)

    def show_uncatalogued_models(self, snapshot):
        body = getattr(self, 'uncatalogued_body', None)
        if body is None:
            return
        body = self.uncatalogued_external_body
        for widget in body.winfo_children():
            widget.destroy()
        rows = [m for m in snapshot.get('models', ())
                if not m['catalogued'] and m['on_disk'] is not True]
        if not rows and not self.uncatalogued_managed_body.winfo_children():
            ttk.Label(body,text='추가로 확인된 모델이 없습니다.',
                      style='Muted.TLabel',wraplength=162).pack(anchor='w')
        for model in rows:
            frame=ttk.Frame(body,padding=(3,5))
            frame.pack(fill='x',pady=2)
            ttk.Label(frame,text=model_display_name(model['tag'],limit=32),
                      style='Manage.Card.TLabel',wraplength=165).pack(anchor='w')
            ttk.Label(frame,text=model['status'],style='Muted.TLabel',
                      wraplength=165).pack(anchor='w')
            # Router-only models are never part of the shared-store deletion plan.
            ttk.Label(frame,text='조회 전용 · 삭제 불가',style='Muted.TLabel',
                      wraplength=165).pack(anchor='w')
        self.uncatalogued_panel.bind_content()
        if hasattr(self,'rewrap_model_side'):self.rewrap_model_side()

    def refresh_external_store_settings(self):
        if not hasattr(self,'external_store_summary'):
            return
        self.run_task('models.external.path',
                      self.services.models.external_store_settings,
                      self.show_external_store_settings,
                      mutate=False,announce=False)

    def show_external_store_settings(self,state):
        if not state.get('supported'):
            message='일반 Ollama 환경변수를 확인할 수 없습니다.'
        elif state.get('connected'):
            message=('일반 Ollama 환경변수: 공용 저장소로 설정됨 · '
                     '실행 중인 서버와 Ollama 앱의 Model location은 별도 확인 필요')
        else:
            actual=state.get('effective') or '(Windows 기본 저장소)'
            message='일반 Ollama 신규 실행 경로: '+actual+' · 연결 필요'
        self.external_store_summary.set(message)

    def connect_external_ollama(self):
        """Never modify another program's user/system configuration silently."""
        path=str(self.services.model_dir)
        if not messagebox.askyesno(
                '일반 Ollama 저장 경로 연결',
                'Windows의 OLLAMA_MODELS를 '+path+' 로 설정할까요?\n\n'
                '다른 터미널에서 실행하는 ollama pull에도 적용됩니다.\n'
                '기존 저장소의 모델은 자동 이동하지 않으며, 새 터미널과 '
                'Ollama 서버를 다시 시작해야 적용됩니다.\n\n'
                'Ollama 데스크톱 앱의 Settings → Model location 값이 '
                '환경변수보다 우선 적용되는 버전도 있으므로 별도로 확인하세요.\n\n'
                '기존 사용자 범위 설정이 있다면 변경될 수 있습니다.',
                parent=self.root):
            return
        def done(result):
            self.log(result.get('message','경로 연결 결과 없음'),
                     level='info' if result.get('ok') else 'error')
            self.show_external_store_settings(result.get('after') or {})
        self.run_task('models.external.connect',
                      self.services.models.connect_external_store,done)

    def load_models_screen(self):
        """First open: one store scan feeds both the catalogue and the stack."""
        def display(pair):
            catalog,stack=pair
            self.show_catalog(catalog)
            self.show_stack(stack)
        self.run_task('models.overview',self.services.models.overview,display,mutate=False)
        self.refresh_gpu_advisor()
        self.load_models_view_preferences()

    def load_catalog(self):
        self.run_task('models.catalog',self.services.models.catalog,self.show_catalog,mutate=False)
        self.refresh_installed_summary()
        self.refresh_gpu_advisor()

    def show_catalog(self,catalog):
        self._catalog=catalog
        tags={row['tag'] for row in catalog['models']}
        if self._gpu_inspected_model not in tags:
            self._gpu_inspected_model=next((tag for tag in catalog['recommended'] if tag in tags),None)
        self.build_catalog_rows(catalog)
        self.update_gpu_advisor_view()
        self.update_choice_summary()
        self.refresh_installed_summary()

    def build_catalog_rows(self,catalog):
        # Refresh should not turn an in-progress manual choice back into the
        # budget recommendation before the user presses Apply.
        previous_choices={tag: var.get() for tag,var in self.choice_vars.items()}
        previous_defaults=getattr(self,'_catalog_choice_defaults',{})
        # Preserve only intentional changes, not untouched old defaults.
        # Otherwise an externally installed model may appear unchecked after
        # refresh and be incorrectly marked for removal.
        self._previous_catalog_choices={
            tag: checked for tag, checked in previous_choices.items()
            if checked != previous_defaults.get(tag,checked)
        }
        for child in self.choice_body.winfo_children():
            child.destroy()
        self._catalog_choice_defaults={}
        self.choice_vars={}
        self.choice_checkbuttons={}
        self.choice_statuses={}
        self.choice_status_labels={}
        self.choice_cards={}
        self.gpu_card_notes={}
        self.catalog_detail_widgets={}
        self.catalog_groups={}
        # What the name/view filter works on: each card with its model tag,
        # the text a search looks in, and each role row of the table.
        self._catalog_cards=[]
        self._catalog_search={}
        self._catalog_role_rows=[]
        groups=group_catalog(catalog)
        # Keep these actions in the scrolling list, not the fixed top toolbar:
        # six full-size buttons overflow the model page at its minimum width.
        tools=ttk.Frame(self.choice_body)
        tools.pack(fill='x',pady=(0,5))
        ttk.Label(tools,text='역할별 모델',style='Section.TLabel').pack(
            side='left',anchor='w')
        if not hasattr(self,'catalog_install_count'):
            self.catalog_install_count=tk.StringVar(master=self.root,value='')
        ttk.Label(tools,textvariable=self.catalog_install_count,
                  style='Muted.TLabel').pack(side='left',padx=(12,0))
        self._roles_all_expanded=False
        def toggle_all_roles():
            self._roles_all_expanded=not self._roles_all_expanded
            self.fold_catalog_roles(self._roles_all_expanded)
            all_roles.configure(text='옵션 모두 접기' if self._roles_all_expanded
                                else '옵션 모두 펼치기')
        all_roles=ttk.Button(tools,text='옵션 모두 펼치기',command=toggle_all_roles)
        all_roles.pack(side='right')
        # Roles are rows and 상/중/하 are columns: one tier of every role lines
        # up under one heading, and every tier card is visible without folding.
        # Each heading says what the level means: the memory a model runs in.
        matrix=CatalogMatrix(self.choice_body,[f'{label} 단계 · {memory}'
                                               for _key,label,memory in catalog['levels']])
        self.catalog_matrix=matrix
        states=self._catalog_states()

        for role in groups['roles']:
            key='role:'+role['key']
            installed_count=len({entry['tag'] for tier in role['tiers']
                                 for entry in ([tier['recommended']] + tier['options'])
                                 if entry is not None and entry['installed']})
            short_title=role['title'].split(' (',1)[0]
            label_cell,cells,options_body=matrix.add_role(
                short_title,f'설치 {installed_count}개',role['desc'])
            self.catalog_groups[key]=MatrixCell(label_cell)
            role_row={'index':len(matrix.row_widgets)-1,'options':None,
                      'options_key':key+':options',
                      'tiers':[cell.body for cell in cells.values()],'option_cells':[]}
            self._catalog_role_rows.append(role_row)
            for tier in role['tiers']:
                primary=tier['recommended']
                label=tier['level_label']
                cell=cells.get(tier['number'])
                if cell is None:
                    continue
                self.catalog_groups[key+':tier:'+str(tier['number'])]=cell
                if primary is None:
                    ttk.Label(cell.body,text=label+' 단계 · 권장 모델 정보 없음',
                              style='Muted.TLabel').pack(anchor='w')
                    continue
                self.add_catalog_row(
                    cell.body,primary,
                    checked=primary['installed'] or primary['recommended'],
                    search_context=short_title)
                featured=tier.get('featured',())
                if featured:
                    hint=ttk.Label(
                        cell.body,
                        text='이미지/OCR 특화 추천 · 기본 자동 설치에는 포함되지 않습니다',
                        style='Muted.TLabel',wraplength=175,justify='left')
                    hint.pack(anchor='w',fill='x',pady=(4,0))
                    wrap_to_parent(hint,inset=12,minimum=120)
                    for model in featured:
                        self.add_catalog_row(
                            cell.body,model,
                            checked=model['installed'] or model['recommended'],
                            search_context=short_title)
            if role['optional_count']:
                options_key=key+':options'
                options=OptionsRow(
                    label_cell,options_body,f"추가 옵션 {role['optional_count']}개",
                    expanded=states.get(options_key,False),
                    on_change=lambda opened,k=options_key: states.__setitem__(k,opened))
                self.catalog_groups[options_key]=options
                role_row['options']=options
                for tier in role['tiers']:
                    # Featured choices already have a card in the tier cell.
                    featured_tags={model['tag'] for model in tier.get('featured',())}
                    extra_models=[model for model in tier['options']
                                  if model['tag'] not in featured_tags]
                    if not extra_models:
                        continue
                    cell=matrix.option_cell(options_body,tier['number'])
                    role_row['option_cells'].append(cell)
                    ttk.Label(cell,text=tier['level_label']+' 단계 선택지',
                              style='Muted.TLabel').pack(anchor='w',pady=(2,0))
                    for model in extra_models:
                        self.add_catalog_row(
                            cell,model,
                            checked=model['installed'] or model['recommended'],
                            search_context=short_title)
            else:
                options_body.grid_remove()

        # Models outside the role table (RAG embedders, other picks) stay in
        # folded sections below it, side by side when there is room.
        columns=CatalogColumns(self.choice_body)
        self.catalog_columns=columns
        extra=groups['extra']
        other=[model for model in extra if model.get('kind')!='embed']
        embeddings=[model for model in extra if model.get('kind')=='embed']
        for key,title,models in (
                ('extra:other','기타 모델 · 역할 외 선택지',other),
                ('extra:embed','RAG 임베딩 · 별도 선택',embeddings)):
            if not models:
                continue
            section=self.add_catalog_group(
                columns.add(),key,
                f"{'RAG 임베딩' if key == 'extra:embed' else '기타 모델'} · {len(models)}개",
                expanded=False)
            for model in models:
                self.add_catalog_row(
                    section.body,model,
                    checked=model['installed'] or model['recommended'],
                    status='선택 모델',show_role=True,search_context=title)
        # Uncurated local tags live in the always-visible narrow right panel.
        # Keep the original managed checkboxes there so they are still included
        # in change plans; never offer deletion for router-only tags.
        for widget in self.uncatalogued_managed_body.winfo_children():
            widget.destroy()
        for tag in catalog['extra_installed']:
            row=ttk.Frame(self.uncatalogued_managed_body,padding=(3,5))
            row.pack(fill='x',pady=2)
            ttk.Label(row,text=model_display_name(tag,limit=32),
                      style='Manage.Card.TLabel',wraplength=162).pack(anchor='w')
            ttk.Button(row,text='GPU에서 보기',command=lambda t=tag:self.inspect_model(t)).pack(anchor='w')
            var=tk.BooleanVar(master=self.root,
                value=self._previous_catalog_choices.get(tag,True))
            self.choice_vars[tag]=var
            self._catalog_choice_defaults[tag]=True
            self.choice_checkbuttons[tag]=[]
            self.choice_statuses[tag]=[]
            self.choice_status_labels[tag]=[]
            status=tk.StringVar(master=self.root)
            self.choice_statuses[tag].append(status)
            label=ttk.Label(row,textvariable=status,style='Model.StateInstalled.TLabel',
                            wraplength=162)
            label.pack(anchor='w')
            self.choice_status_labels[tag].append(label)
            box=ttk.Checkbutton(row,text='유지 (해제=삭제)',variable=var,
                                command=self.update_choice_summary,
                                style='Card.TCheckbutton')
            box.pack(anchor='w')
            self.choice_checkbuttons[tag].append(box)

        self._catalog_pack_order=self._snapshot_card_order()
        self.choice_scroller.bind_content()
        self.uncatalogued_panel.bind_content()
        if hasattr(self,'rewrap_model_side'):self.rewrap_model_side()
        # A refresh keeps whatever the user is searching for.
        self.apply_catalog_filter(scroll=False)

    # ── catalogue filter (찾기 · 보기) ────────────────────────────────────
    def _snapshot_card_order(self):
        """Each card container's packed children in order, with their pack
        options and, for model cards, their tag - so hidden cards come back
        exactly where they were."""
        tags={str(card):tag for tag,card in self._catalog_cards}
        order=[]
        for container in dict.fromkeys(card.master for _tag,card in self._catalog_cards):
            children=[]
            for child in container.pack_slaves():
                info={k:v for k,v in child.pack_info().items() if k!='in'}
                children.append((child,info,tags.get(str(child))))
            order.append((container,children))
        return order

    def catalog_filter(self):
        """(search words, view key) the catalogue is filtered by now."""
        text=getattr(self,'catalog_filter_text',None)
        view=getattr(self,'catalog_filter_view',None)
        return ((text.get() if text is not None else '').strip(),
                catalog_view_key(view.get()) if view is not None else 'all')

    def schedule_catalog_filter(self):
        """Filter once typing pauses instead of re-laying out every keystroke."""
        pending=getattr(self,'_catalog_filter_after',None)
        if pending:
            try:self.root.after_cancel(pending)
            except tk.TclError:pass
        self._catalog_filter_after=self.root.after(150,self._run_scheduled_filter)

    def _run_scheduled_filter(self):
        self._catalog_filter_after=None
        self.apply_catalog_filter()

    def apply_catalog_filter(self,*,scroll=True):
        """Show only the cards that match the search and the view.

        Cards are unpacked and re-packed in their recorded order, never
        rebuilt, so checkboxes keep their state. A role whose cards all miss
        leaves the table; options rows and the sections below open while they
        hold a match and go back to the user's own fold state afterwards."""
        order=getattr(self,'_catalog_pack_order',None)
        if order is None:
            return
        query,view=self.catalog_filter()
        active=bool(query) or view!='all'
        installed=self.catalog_installed()
        selected=self.selected_tags()
        visible={tag for tag,text in self._catalog_search.items()
                 if not active or matches_filter(text,query,view,
                                                 installed=tag in installed,
                                                 selected=tag in selected)}
        shown=set()
        for container,children in order:
            any_card=any(tag in visible for _child,_info,tag in children if tag)
            if any_card:
                shown.add(str(container))
            for child,_info,_tag in children:
                child.pack_forget()
            packed=False
            for child,info,tag in children:
                if (tag in visible) if tag else (any_card or not active):
                    child.pack(**info)
                    packed=True
            if not packed:
                # Tk leaves a frame at its old size once its last packed child
                # goes; ask for 1px so the emptied cell stops holding the row open.
                container.configure(height=1)
        states=self._catalog_states()
        matrix=getattr(self,'catalog_matrix',None)
        for role in self._catalog_role_rows:
            in_tiers=any(str(cell) in shown for cell in role['tiers'])
            in_options=any(str(cell) in shown for cell in role['option_cells'])
            show=not active or in_tiers or in_options
            if matrix is not None:
                matrix.set_row_visible(role['index'],show)
            options=role['options']
            if options is None:
                continue
            if not show:
                options.body.grid_remove()
            else:
                options.set_expanded(in_options if active
                                     else states.get(role['options_key'],False),
                                     notify=False)
        for key,section in self.catalog_groups.items():
            if key.startswith('extra:') and key.count(':')==1:
                section.set_expanded(str(section.body) in shown if active
                                     else states.get(key,False),notify=False)
        if hasattr(self,'catalog_filter_count'):
            if not active:
                self.catalog_filter_count.set('')
            elif visible:
                self.catalog_filter_count.set(f'{len(visible)}개 표시')
            else:
                self.catalog_filter_count.set('조건에 맞는 모델이 없습니다')
        if scroll:
            self.choice_scroller.canvas.yview_moveto(0)

    def _catalog_states(self):
        """Fold state the user chose, kept across catalogue refreshes."""
        states=getattr(self,'_catalog_group_state',None)
        if states is None:
            states=self._catalog_group_state={}
        return states

    def add_catalog_group(self,parent,key,title,*,expanded=False,compact=False):
        states=self._catalog_states()
        section=ModelAccordion(
            parent,title,expanded=states.get(key,expanded),compact=compact,
            on_change=lambda opened,k=key: states.__setitem__(k,opened))
        self.catalog_groups[key]=section
        return section

    def add_catalog_row(self,parent,model,*,checked,status='',show_role=False,
                        search_context=''):
        tag=model['tag']
        var=self.choice_vars.get(tag)
        if var is None:
            var=tk.BooleanVar(
                master=self.root,
                value=getattr(self,'_previous_catalog_choices',{}).get(tag,checked))
            self.choice_vars[tag]=var
            self._catalog_choice_defaults[tag]=checked
        # Compact card, three lines: name · GPU / checkbox · badge / size · note · details.
        card=ttk.Frame(parent,style='Model.CardMissing.TFrame',padding=(6,4))
        card.pack(fill='x',pady=2)
        self.choice_cards.setdefault(tag,[]).append(card)
        if hasattr(self,'_catalog_cards'):
            self._catalog_cards.append((tag,card))
            # One model can sit in several roles; a search for any of them finds it.
            text=search_text(model,search_context)
            known=self._catalog_search.get(tag,'')
            self._catalog_search[tag]=text if not known else known+' '+text
        state_text=tk.StringVar(master=self.root)
        self.choice_statuses.setdefault(tag,[]).append(state_text)
        visible_name=model_display_name(tag) if model.get('desc') else tag
        # Put the inspector beside the title instead of adding a fourth row
        # of controls to every compact model card.
        heading=ttk.Frame(card,style='Manage.CardBody.TFrame')
        heading.pack(fill='x')
        name_label=ttk.Label(heading,text=visible_name,
                             style='Manage.Card.TLabel',wraplength=140,
                             justify='left')
        name_label.pack(side='left',fill='x',expand=True)
        wrap_to_parent(name_label,inset=60,minimum=110)
        ttk.Button(heading,text='GPU',style='Manage.Details.TButton',
                   command=lambda t=tag:self.inspect_model(t)).pack(
                       side='right',padx=(3,0))
        # The checkbox's meaning depends on what is actually on disk.
        # "selected" is a future intent, never proof that the file exists.
        choice_label='유지 (해제=삭제)' if model['installed'] else '이 모델 설치'
        # The disk/plan badge sits on the checkbox line, where the decision is made.
        choice_row=ttk.Frame(card,style='Manage.CardBody.TFrame')
        choice_row.pack(fill='x',pady=(1,0))
        # Both stay children of the card (callers find the card as box.master)
        # and are only placed in the row.
        label=ttk.Label(card,textvariable=state_text,style='Model.StateMissing.TLabel',
                        justify='center')
        label.pack(in_=choice_row,side='right',padx=(6,0))
        # Choosing a model also shows what it would take on the GPU.
        box=ttk.Checkbutton(card,text=choice_label,variable=var,
                            command=lambda t=tag:(self.update_choice_summary(),
                                                  self.inspect_model(t,reveal=False)),
                            style='Card.TCheckbutton')
        box.pack(in_=choice_row,side='left')
        self.choice_status_labels.setdefault(tag,[]).append(label)
        # In the narrow four-column grid the badge would be cut off beside the
        # checkbox text; there it wraps onto two lines instead.
        def fit_badge(_event=None,row=choice_row,badge=label,check=box,text=state_text):
            # Compare with the text's own width, not the label's: the label
            # shrinks once it wraps, which would undo the wrap and loop.
            try:font=tkfont.nametofont(ttk.Style(badge).lookup(badge.cget('style'),'font') or 'TkDefaultFont')
            except tk.TclError:font=tkfont.Font(root=badge,font=ttk.Style(badge).lookup(badge.cget('style'),'font'))
            natural=font.measure(text.get())+16
            room=row.winfo_width()-check.winfo_reqwidth()-12
            # Two fixed states (one line / about half width): following the room
            # pixel by pixel resized the row, which changed the room again.
            wanted=0 if room<=0 or room>=natural else max(64,int(natural*.6))
            if str(badge.cget('wraplength'))!=str(wanted):
                badge.configure(wraplength=wanted)
        state_text.trace_add('write',lambda *_:fit_badge())
        choice_row.bind('<Configure>',fit_badge,add='+')
        self.choice_checkbuttons.setdefault(tag,[]).append(box)
        # Size, note and the details toggle share one line under the checkbox.
        # The labels stay children of the card and are only placed in the row.
        meta=ttk.Frame(card,style='Manage.CardBody.TFrame')
        meta.pack(fill='x',padx=(20,0))
        details=[status] if status else []
        if model.get('size_gb'):
            details.append(f"~{model['size_gb']:.1f} GB")
        if show_role and model.get('role'):
            details.append(model['role'])
        size_label=None
        if details:
            size_label=ttk.Label(card,text=' · '.join(details),style='Manage.CardMuted.TLabel')
            size_label.pack(in_=meta,side='left')
        if model.get('desc'):
            # Full descriptions are valuable, but repeating them for every
            # recommended tier made the comparison impractically tall.
            # Display details only when requested, per shared model tag.
            desc=ttk.Label(card,text='전체 태그: '+tag+'\n'+model['desc'],
                           style='Manage.CardMuted.TLabel',
                           wraplength=150,justify='left')
            wrap_to_parent(desc,inset=38,minimum=110)
            opened=getattr(self,'_catalog_detail_state',{}).get(tag,False)
            detail_button=ttk.Button(
                card,text='설명 접기 ▲' if opened else '설명 보기 ▼',
                style='Manage.Details.TButton',
                command=lambda model_tag=tag:self.toggle_catalog_detail(model_tag))
            detail_button.pack(in_=meta,side='right')
            if opened:
                desc.pack(anchor='w',fill='x',padx=(20,0),pady=(3,0))
            self.catalog_detail_widgets.setdefault(tag,[]).append((desc,detail_button))
        if model.get('note'):
            # Beside the size when it fits; on its own line under it when the
            # card is narrow. Decided from the text's own width (two fixed
            # states), so re-placing the label cannot feed back into the check.
            note_text=tk.StringVar(master=self.root,value=model['note'])
            self.gpu_card_notes.setdefault(tag,[]).append((model['note'],note_text))
            note_label=ttk.Label(card,textvariable=note_text,style='Manage.CardMuted.TLabel',
                                 justify='left',wraplength=150)
            wrap_to_parent(note_label,inset=38,minimum=110)
            def place_note(_event=None,label=note_label,row=meta,text=note_text):
                font=tkfont.nametofont('TkDefaultFont')
                try:font=tkfont.Font(root=label,font=ttk.Style(label).lookup(label.cget('style'),'font'))
                except tk.TclError:pass
                used=sum(widget.winfo_reqwidth()+8 for widget in row.pack_slaves() if widget is not label)
                inline=row.winfo_width()-used>=font.measure(text.get())+12
                where=str(label.pack_info().get('in')) if label.winfo_manager() else ''
                if inline and where!=str(row):
                    label.pack_forget()
                    label.pack(in_=row,side='left',padx=(8,0))
                elif not inline and where!=str(card):
                    label.pack_forget()
                    label.pack(in_=card,after=row,anchor='w',padx=(20,0))
            note_label.pack(in_=meta,side='left',padx=(8,0))
            meta.bind('<Configure>',place_note,add='+')
            note_text.trace_add('write',lambda *_:place_note())

    def toggle_catalog_detail(self,tag):
        if not hasattr(self,'_catalog_detail_state'):
            self._catalog_detail_state={}
        opened=not self._catalog_detail_state.get(tag,False)
        self._catalog_detail_state[tag]=opened
        for desc,button in self.catalog_detail_widgets.get(tag,()):
            if opened:
                desc.pack(anchor='w',fill='x',padx=(20,0),pady=(3,0))
            else:
                desc.pack_forget()
            button.configure(text='설명 접기 ▲' if opened else '설명 보기 ▼')

    def fold_catalog_roles(self, expanded):
        """Open or close every foldable part: each role's options row and the
        sections below the table. Tier cards are always visible."""
        for key, section in getattr(self, 'catalog_groups', {}).items():
            if key.endswith(':options') or (key.startswith('extra:') and key.count(':') == 1):
                section.set_expanded(expanded)

    def selected_tags(self):
        return {tag for tag,var in self.choice_vars.items() if var.get()}

    def set_selection(self,mode):
        catalog=getattr(self,'_catalog',None)
        if catalog is None:return
        recommended=set(catalog['recommended'])
        installed={m['tag'] for m in catalog['models'] if m['installed']}|set(catalog['extra_installed'])
        for tag,var in self.choice_vars.items():
            if mode=='all':var.set(True)
            elif mode=='none':var.set(False)
            else:var.set(tag in recommended or tag in installed)
        self.update_choice_summary()

    def update_choice_summary(self):
        catalog=getattr(self,'_catalog',None)
        if catalog is None:return
        # The visible install state must not depend on disk free-space
        # estimation succeeding. It is known from the catalogue scan.
        installed=self.catalog_installed()
        if hasattr(self,'catalog_install_count'):
            total=len(catalog['models'])+len(catalog['extra_installed'])
            self.catalog_install_count.set(f'현재 설치 {len(installed)}/{total}개')
        for tag, labels in getattr(self,'choice_statuses',{}).items():
            selected=bool(self.choice_vars[tag].get())
            if tag in installed:
                state='● 설치됨 · 유지' if selected else '● 설치됨 · 삭제 예정'
                style='Model.StateInstalled.TLabel' if selected else 'Model.StateRemove.TLabel'
            else:
                state='○ 미설치 · 설치 예정' if selected else '○ 미설치'
                style='Model.StateInstall.TLabel' if selected else 'Model.StateMissing.TLabel'
            for variable in labels:
                variable.set(state)
            for label in self.choice_status_labels.get(tag,()):
                label.configure(style=style)
            for card in getattr(self,'choice_cards',{}).get(tag,()):
                card.configure(style=style.replace('.State','.Card').replace('.TLabel','.TFrame'))

        try:plan=self.services.models.plan_changes(self.selected_tags(),installed=installed)
        except Exception as exc:
            self.choice_summary.set('선택 계산 실패: '+str(exc))
            if hasattr(self,'choice_summary_label'):
                self.choice_summary_label.configure(style='Model.SummaryRemove.TLabel')
            self.choice_storage.set('설치 계획을 확인할 수 없습니다.')
            self.choice_storage_label.configure(style='Alert.TLabel')
            self.apply_button.state(['disabled'])
            return
        self._plan=plan
        self._model_confirm_signature=None
        if hasattr(self,'apply_button'):
            self.apply_button.configure(text='선택대로 적용')
        # Name what applying will touch: a count alone sent the user back up
        # through thirty cards to find which ones they had changed.
        if plan['remove']:
            also=(f" · 설치 {len(plan['install'])}개: {self.plan_names(plan['install'])}"
                  if plan['install'] else '')
            self.choice_plan.set(
                f"주의 · {len(plan['remove'])}개가 삭제 대상입니다: "
                f"{self.plan_names(plan['remove'])}{also}. "
                "적용을 누르면 이 화면에서 한 번 더 확인합니다.")
        elif plan['install']:
            self.choice_plan.set(
                f"{len(plan['install'])}개 다운로드 예정: {self.plan_names(plan['install'])}"
                " (역할이 겹쳐도 한 번만 받음)")
        else:
            self.choice_plan.set("변경 사항 없음 · 체크된 모델은 그대로 유지합니다.")
        self.choice_summary.set(f"설치 예정 {len(plan['install'])}개 (최대 ~{plan['download_gb']:.1f} GB)"
                                f"   ·   삭제 예정 {len(plan['remove'])}개")
        if hasattr(self,'choice_summary_label'):
            self.choice_summary_label.configure(
                style='Model.SummaryRemove.TLabel' if plan['remove'] else 'Section.TLabel')
        self.choice_storage.set(self.storage_line(plan))
        # A selection that cannot fit is shown as a problem, not as a number the
        # user is expected to compare themselves mid-download.
        short=plan['fits'] is False and plan['install']
        self.choice_storage_label.configure(style='Alert.TLabel' if short else 'Muted.TLabel')
        self.apply_button.state(['!disabled'] if plan['install'] or plan['remove'] else ['disabled'])

    PLAN_NAMES_SHOWN=3
    PLAN_NAME_LIMIT=24

    @classmethod
    def plan_names(cls,tags):
        """Short names of the first few models in a change plan, then '외 N개'."""
        tags=list(tags)
        names=', '.join(model_display_name(tag,limit=cls.PLAN_NAME_LIMIT) for tag in tags[:cls.PLAN_NAMES_SHOWN])
        rest=len(tags)-cls.PLAN_NAMES_SHOWN
        return names+(f' 외 {rest}개' if rest>0 else '')

    SHARING_UNKNOWN='다른 계정도 쓸 수 있는지 확인하지 못했습니다.'

    def show_sharing(self,state):
        if not state:
            self.sharing_summary.set(self.SHARING_UNKNOWN);return
        every=state.get('every_account')
        if every is True:
            text='이 PC의 모든 Windows 계정이 같은 모델을 사용합니다 · 설치·삭제는 LocalAI 관리자만 합니다.'
        elif every is None:
            text=self.SHARING_UNKNOWN
        else:
            text='공용 모델 저장소 보호가 완전하지 않습니다. '+' '.join(state.get('reasons') or ())
        if state.get('can_manage') is False:
            text+=' · '+(state.get('manage_reason') or '이 계정은 모델을 바꿀 수 없습니다.')
        self.sharing_summary.set(text)
        button=getattr(self,'sharing_button',None)
        if button is not None:
            # Offer the fix only where there is something the program can fix;
            # a user-scope override is that account's own setting.
            button.configure(state='normal' if state.get('repairable') else 'disabled')

    def repair_sharing(self):
        def done(result):
            self.show_sharing(result)
            if result.get('every_account') is True:
                self.log('모델 저장소를 보호했습니다 (읽기: 모든 계정 · 변경: 관리자): '+result['path'])
            else:
                self.log('모델 저장소 보호를 끝내지 못했습니다. LocalAI 관리자 계정에서 다시 시도하세요. '
                         +' '.join(result.get('reasons') or ()),level='error')
        self.run_task('models.sharing',self.services.models.repair_sharing,done)

    def storage_line(self,plan):
        store=plan['storage']
        where='받는 곳 '+store['path']
        if store.get('shared'):
            where+=' (이 PC의 모든 Windows 계정이 함께 씁니다)'
        elif store.get('per_user'):
            where+=' (이 계정 전용 — 다른 계정은 다시 받아야 합니다)'
        if not store['exists']:
            where+=' (아직 없음 — 첫 설치 때 만들어집니다)'
        if plan['free_gb'] is None:
            return where+'  ·  남은 공간을 확인할 수 없습니다'
        line=where+f"  ·  남은 공간 {plan['free_gb']:.1f} GB"
        if plan['install'] and plan['fits'] is False:
            line+=f"  ·  {plan['download_gb']-plan['free_gb']:.1f} GB 부족합니다"
        return line

    def catalog_installed(self):
        catalog=getattr(self,'_catalog',None)
        if catalog is None:return set()
        return {m['tag'] for m in catalog['models'] if m['installed']}|set(catalog['extra_installed'])

    def apply_selection(self):
        if self.runner.busy('models.apply'):return
        # Only a LocalAI administrator changes the shared store. Say so before
        # computing a plan, starting Ollama or downloading anything.
        check=getattr(self.services.models,'management_access',None)
        if callable(check):
            try:access=check(refresh=True)
            except Exception as exc:access={'allowed':False,'reason':'권한 확인 실패: '+str(exc)}
            if not access.get('allowed',True):
                reason=access.get('reason') or '이 계정은 모델을 설치·삭제할 수 없습니다.'
                if hasattr(self,'choice_plan'):self.choice_plan.set(reason)
                self.log(reason,level='error');return
        try:plan=self.services.models.plan_changes(self.selected_tags(),installed=self.catalog_installed())
        except Exception as exc:self.log('선택 계산 실패: '+str(exc),level='error');return
        if not plan['install'] and not plan['remove']:
            self.log('변경할 내용이 없습니다.');return

        signature=(tuple(plan['install']),tuple(plan['remove']))
        # Two things are worth a second press on the same screen: deleting
        # models, and a download the store has no room for (it would fail
        # tens of gigabytes in, after the user has walked away).
        short=bool(plan['install']) and plan.get('fits') is False
        if (plan['remove'] or short) and self._model_confirm_signature!=signature:
            self._model_confirm_signature=signature
            reasons=[]
            if plan['remove']:
                reasons.append(f"삭제 {len(plan['remove'])}개가 포함됩니다")
            if short:
                reasons.append(self.storage_line(plan)+' · 다운로드가 중간에 실패할 수 있습니다')
            self.apply_button.configure(text='삭제 포함 적용 확인' if plan['remove'] else '공간 부족 · 그래도 적용')
            self.choice_plan.set(' · '.join(reasons)+' · 같은 버튼을 한 번 더 누르면 설치/삭제를 시작합니다.')
            if hasattr(self,'model_progress_text'):
                self.model_progress_text.set('확인 필요 — 적용 버튼을 한 번 더 눌러 진행')
            self.log(' · '.join(reasons)+'. 같은 화면의 적용 버튼을 한 번 더 누르면 진행합니다.')
            return

        self._model_confirm_signature=None
        self.apply_button.configure(text='선택대로 적용')
        self.apply_button.state(['disabled'])
        if hasattr(self,'model_progress'):
            self.model_progress.configure(value=0)
        if hasattr(self,'model_progress_text'):
            self.model_progress_text.set(
                f"준비 중 · 설치 {len(plan['install'])}개 · 삭제 {len(plan['remove'])}개")
        self._model_steps=StageTracker(model_plan(removes=len(plan['remove']),installs=len(plan['install'])))
        self.show_model_steps(self._model_steps.snapshot(),
                              f"설치 {len(plan['install'])}개 · 삭제 {len(plan['remove'])}개")

        def work():
            done={'install':[],'remove':[],'failed':[]}
            say=lambda text:self.services.events.emit('runtime.progress',{'message':'models.apply: '+text})
            # 단계 바뀜은 받기 진행과 같은 이벤트 줄로 보내 화면 스레드에서 순서대로 처리한다
            stage=lambda key,item=0,items=0,model='':self.services.events.emit('runtime.progress',{
                'service':'models','stage':key,'item':item,'items':items,'model':model})
            stage('prepare',model='Ollama 준비 확인')
            say('시작 · Ollama 준비 확인 중 (설치 %d개 · 삭제 %d개)' % (len(plan['install']),len(plan['remove'])))
            try:
                self.services.setup.ensure_model_runtime(download=bool(plan['install']))
            except Exception as exc:
                done['failed'].append(('prepare','Ollama',str(exc)))
                return done
            for index,tag in enumerate(plan['remove'],1):
                stage('remove',index,len(plan['remove']),tag)
                self.services.events.emit('runtime.progress', {
                    'service':'models','model':tag,'status':'삭제 중'})
                try:
                    self.services.setup.remove_model(tag);done['remove'].append(tag)
                    say('삭제 완료 %d/%d · %s' % (index,len(plan['remove']),tag))
                except Exception as exc:done['failed'].append(('remove',tag,str(exc)))
            for index,tag in enumerate(plan['install'],1):
                if self.runner.cancel.is_set():break
                stage('install',index,len(plan['install']),tag)
                say('설치 시작 %d/%d · %s' % (index,len(plan['install']),tag))
                try:
                    self.services.setup.install_model(tag,cancel=self.runner.cancel);done['install'].append(tag)
                    say('설치 완료 %d/%d · %s' % (index,len(plan['install']),tag))
                except Exception as exc:done['failed'].append(('install',tag,str(exc)))
            return done

        def finished(done):
            self.apply_button.configure(text='선택대로 적용')
            self.apply_button.state(['!disabled'])
            steps,self._model_steps=self._model_steps,None
            if hasattr(self,'model_progress'):
                if not done['failed'] and steps is not None:
                    show_steps(self.model_stage_badge,steps.finish())
                else:
                    show_steps(self.model_stage_badge,None)
                self.model_progress.configure(value=100 if not done['failed'] else 0)
            if hasattr(self,'model_progress_text'):
                self.model_progress_text.set(
                    f"완료 · 설치 {len(done['install'])} · 삭제 {len(done['remove'])}"
                    + (f" · 실패 {len(done['failed'])}" if done['failed'] else ''))
            for kind,tag,error in done['failed']:
                self.log(kind+' 실패 '+tag+': '+error,level='error')
            self.log(f"설치 {len(done['install'])}개 · 삭제 {len(done['remove'])}개 완료"
                     + (f" · 실패 {len(done['failed'])}개" if done['failed'] else ''),
                     level='error' if done['failed'] else 'success')
            self.load_catalog();self.refresh_stack();self.refresh_installed_summary()
            if 'models' in self.pages:self.refresh_models()

        def failed(exc):
            self.apply_button.configure(text='선택대로 적용')
            self.apply_button.state(['!disabled'])
            self._model_steps=None
            if hasattr(self,'model_progress'):
                show_steps(self.model_stage_badge,None)
                self.model_progress.configure(value=0)
            if hasattr(self,'model_progress_text'):
                self.model_progress_text.set('실패 · '+str(exc))

        if not self.run_task('models.apply',work,finished,error=failed):
            self._model_steps=None
            if hasattr(self,'model_stage_badge'):
                show_steps(self.model_stage_badge,None)
        else:
            ahead=self.runner.mutations_ahead('models.apply')
            if ahead and hasattr(self,'model_progress_text'):
                self.model_progress_text.set('대기 중 · '+', '.join(ahead)+' 작업이 끝나면 시작합니다')

    def refresh_health(self,*,fresh=False):
        if fresh:
            self.log('상태 확인 중 · Ollama / Docker / Chat / Search')
        def display(status):
            shown=lambda value:'ready' if value is True else 'stopped' if value is False else 'unknown'
            header_keys=('ollama','docker','chat','search')
            self.health.set('    '.join(
                key.title()+': '+shown(status.get(key)) for key in header_keys
            ))
            if fresh:
                summary=' · '.join(key.title()+'='+shown(status.get(key)) for key in header_keys)
                elapsed=status.get('probe_seconds')
                suffix=(' · %.1f초' % elapsed) if isinstance(elapsed,(int,float)) else ''
                self.log('상태 확인 완료 · '+summary+suffix)
            store=status.get('ollama_store')
            if hasattr(self,'chat_text') and not self.services.chat.attempted:
                set_text(
                    self.chat_text,
                    'Chat 준비 상태\n\n'
                    'AnythingLLM image: '+shown(status.get('chat_image'))+'\n'
                    'AnythingLLM + Ollama/model connection: '+shown(status.get('chat'))+'\n'
                    'Ollama: '+shown(status.get('ollama'))+
                    (('\n  └ '+str(store)) if isinstance(store,str) else '')+'\n'
                    'Docker: '+shown(status.get('docker'))+
                    '\n\nChat 시작을 누르면 Network → Ollama → AnythingLLM → model 순으로 검증합니다.'
                )
            # Before anything is started the readiness line reports the poll,
            # so the page is never blank about why it is not ready.
            if not self.services.chat.attempted and not self._chat_starting:
                private_warning=status.get('records_private')
                if isinstance(private_warning,str):
                    self.set_chat_state('Waiting',private_warning)
                elif status.get('ollama') is False:
                    self.set_chat_state('Waiting','Ollama 가 응답하지 않습니다 · '
                        '[Chat 시작]을 누르면 이 창이 직접 시작합니다.')
                elif isinstance(store,str) and ('로컬 모델이 없습니다' in store
                                                or '읽고 있지 않습니다' in store):
                    self.set_chat_state('Waiting',store)
                elif status.get('chat_image') is False:
                    self.set_chat_state('Waiting','AnythingLLM 이미지가 없습니다 · '
                        '[설치 / 복구]에서 먼저 받으세요.')
                else:
                    self.set_chat_state('Waiting','준비 안 됨 · [Chat 시작]을 누르세요'
                        +((' · '+str(store)) if isinstance(store,str) else ''))
            active=self.services.network.mode
            if hasattr(self,'network_text'):set_text(self.network_text,'Pinned mode: '+(active.value if active else '(none)')+
                '\nRuntime ownership in this window: '+str(self.services.owner.owned)+
                '\n\nPreferences apply to the next session. Block reuses canonical relay quiescence and internal-network verification.')
            if hasattr(self,'system_text'):set_text(self.system_text,json.dumps(status,indent=2)+
                '\n\n공용 (이 PC 의 모든 계정) ─ Environment: '+str(self.services.env)+
                '\n공용 ─ Models: '+str(self.services.model_dir)+
                '\n내 계정 전용 ─ '+self.services.account_label()+': '+str(self.services.data))
        # Health is background telemetry, not user work. Keep failures visible,
        # but do not flood the shared activity log with "health .../completed".
        self.run_task('health',lambda:self.services.system.health(fresh=fresh),display,mutate=False,announce=False)

    def reset_setup_options(self):
        if hasattr(self,'setup_sandbox'):
            self.setup_sandbox.set(True)
            self.setup_build.set(True)
            self.setup_search.set(True)
            self.setup_build_check.configure(state='normal')
            self.setup_status.set('대기 · 기본 설치 구성을 선택했습니다.')

    def setup_options(self):
        sandbox=bool(self.setup_sandbox.get()) if hasattr(self,'setup_sandbox') else True
        build=(bool(self.setup_build.get()) if hasattr(self,'setup_build') else True) and sandbox
        search=bool(self.setup_search.get()) if hasattr(self,'setup_search') else True
        return {'sandbox':sandbox,'build':build,'search':search}

    def apply_setup_cli_options(self, *, skip_sandbox=False, skip_build=False,
                                skip_search=False):
        """Reflect RUN.bat --install/--skip-* choices in the one Setup form."""
        if not hasattr(self,'setup_sandbox'):
            return
        self.setup_sandbox.set(not bool(skip_sandbox))
        self.setup_build.set(not bool(skip_build) and not bool(skip_sandbox))
        self.setup_search.set(not bool(skip_search))
        self.setup_build_check.configure(
            state='normal' if self.setup_sandbox.get() else 'disabled')

    def cancel_setup(self):
        if not self.runner.busy('setup.repair'):
            return
        self._setup_cancel.set()
        if hasattr(self,'setup_status'):
            self.setup_status.set('취소 요청 중 · 설치 프로세스를 안전하게 종료하고 있습니다.')
        if hasattr(self,'setup_cancel_button'):
            self.setup_cancel_button.configure(state='disabled')
        self.log('Setup: 취소 요청을 전달했습니다.')

    def repair(self):
        if self.services.chat.started or self.services.agent.opened:
            self.log('Stop active sessions before Setup / Repair.',level='error');return
        if self.runner.busy('setup.repair'):
            self.log('설치 / 복구가 이미 진행 중입니다.');return

        options=self.setup_options()
        self._setup_cancel.clear()
        if hasattr(self,'setup_start_button'):
            self.setup_start_button.configure(state='disabled')
        if hasattr(self,'setup_cancel_button'):
            self.setup_cancel_button.configure(state='normal')
        if hasattr(self,'setup_status'):
            parts=['Sandbox '+('ON' if options['sandbox'] else 'OFF'),
                   'Build '+('ON' if options['build'] else 'OFF'),
                   'Search '+('ON' if options['search'] else 'OFF')]
            self.setup_status.set('진행 중 · '+' · '.join(parts))

        # Setup work is exactly the moment users need the activity stream. Open
        # it for this session without changing their saved fold preference.
        if not getattr(self,'_activity_visible',False):
            self._activity_setup_temporary=True
            self._activity_visible=True
            self._apply_activity_visibility()

        self.log('Setup: 같은 창에서 설치 / 복구를 시작합니다.')
        self.log('Setup options: '+str(options))

        def work():
            return self.services.setup.repair(
                options,
                cancel=lambda: self._setup_cancel.is_set() or self.runner.cancel.is_set(),
            )

        def unlock():
            if hasattr(self,'setup_start_button'):
                self.setup_start_button.configure(state='normal')
            if hasattr(self,'setup_cancel_button'):
                self.setup_cancel_button.configure(state='disabled')

        def done(_result):
            unlock()
            self._setup_cancel.clear()
            if hasattr(self,'setup_status'):
                self.setup_status.set('완료 · 설치 / 복구가 끝났습니다. 상태를 다시 확인합니다.')
            self.log('설치 / 복구 완료 · 상태를 다시 확인합니다.',level='success')
            self.refresh_health(fresh=True)

        def failed(exc):
            unlock()
            cancelled=self._setup_cancel.is_set()
            self._setup_cancel.clear()
            if hasattr(self,'setup_status'):
                self.setup_status.set(('취소됨 · ' if cancelled else '실패 · ')+str(exc))
            self.refresh_health(fresh=True)

        self.run_task('setup.repair',work,done,error=failed)


    def maintenance(self,key,host='setup'):
        if self.services.chat.started or self.services.agent.opened:
            self.log('Stop active sessions before maintenance.',level='error');return
        try:p=self.presenter(host)
        except Exception as exc:self.log(str(exc),level='error');return
        self.run_task('setup.'+key,lambda:self.services.setup.maintenance(key,p))

    def defer_save(self,name,save,delay=800):
        """잦은 설정 변경(입력·선택)을 delay ms 동안 모아 한 번 저장한다. 같은 이름의 대기 중 저장은
        새로 미룬다. 창을 닫을 때 대기 중인 저장은 flush_deferred_saves가 바로 실행한다."""
        pending=self._deferred_saves.pop(name,None)
        if pending is not None:
            self.root.after_cancel(pending[0])
        def run():
            self._deferred_saves.pop(name,None)
            save()
        self._deferred_saves[name]=(self.root.after(delay,run),save)

    def flush_deferred_saves(self):
        """대기 중인 설정 저장을 지금 실행한다. 바꾸자마자 창을 닫으면 저장 전에 창이 닫혀
        다음 실행 때 직전 설정이 사라졌다."""
        for name,(job,save) in list(self._deferred_saves.items()):
            self._deferred_saves.pop(name,None)
            try:self.root.after_cancel(job)
            except tk.TclError:pass
            try:save()
            except Exception as exc:self.log('설정 저장 실패('+name+'): '+str(exc),level='error')

    def request_close(self):
        if self.closing:return
        # 닫기 전에 저장: 저장 작업도 아래 종료 대기(runner.busy)에 포함되어 끝난 뒤 창이 닫힌다.
        self.flush_deferred_saves()
        self._polling_before_close = self._polling
        self.closing=True
        self._setup_cancel.set()
        self.runner.cancel.set();self._polling=False
        # 번역 중이면 모델 응답을 기다리지 않고 끊어 창이 '응답 없음'으로 멈추지 않게 한다.
        translator=getattr(self.services,'translator',None)
        if translator is not None and hasattr(translator,'abort'):translator.abort()
        subtitles=getattr(self.services,'subtitles',None)
        if subtitles is not None and hasattr(subtitles,'abort'):subtitles.abort()
        session=self.services.agent.session
        if session is not None:
            session.closing.set()
            # An Agent turn already running keeps shutdown queued behind it, and
            # a model turn can last minutes. Interrupt it the way the Stop button
            # does, on the read pool so it does not queue behind that same turn.
            self.runner.submit('agent.interrupt',session.stop_turn,lambda _:None,
                lambda exc:self.log('agent.interrupt: '+str(exc),level='error'),mutate=False)
        for p in self.presenters.values():
            fn=getattr(p,'_on_user_cancel',None)
            if callable(fn):fn()
        for button in self.nav.values():button.configure(state='disabled')
        self.log('Closing: waiting for active operations and verified session shutdown. Finish any open approval/installer prompts.')

    def _restore_after_failed_close(self, exc):
        """Restore the usable desktop state after verified shutdown is refused."""
        self.closing=False
        self._shutdown_started=False
        self._polling=self._polling_before_close
        self.runner.cancel.clear()
        for button in self.nav.values():
            button.configure(state='normal')
        self.log(str(exc)+' Window retained; retry Session stop.')

    def _tick(self):
        if self.closed:return
        # Progress a worker emitted happened before that worker's result, so
        # drain the events first. The other order printed the failure above the
        # steps that led to it, and let a completion callback close the Chat
        # trail before the very messages explaining it had been shown.
        for _ in range(100):
            try:event=self.events.get_nowait()
            except queue.Empty:break
            try:self._handle_event(event)
            except Exception as exc:
                # One message that cannot be drawn must not end this loop: it
                # also finishes every task and closes the window.
                self.log('화면 표시 오류('+event.topic+'): '+str(exc),level='error')
        if self.closed:return
        try:self.runner.drain()
        except Exception as exc:
            # 오류 안내가 실패해도 이 순환은 이어져야 한다(다음 작업 완료·창 닫기를 맡는다).
            self.log('작업 결과 표시 오류: '+str(exc),level='error')
        if self.closed:return
        if self.closing and self.runner.busy() and not self._shutdown_started:
            # Say what closing is waiting for, once per change, instead of a
            # disabled window that looks frozen.
            waiting=tuple(self.runner.pending())
            if waiting!=getattr(self,'_close_waiting',None):
                self._close_waiting=waiting
                self.log('종료 대기 중: '+', '.join(waiting)+' (진행 중인 작업이 멈추면 바로 닫힙니다)')
        if self.closing and not self.runner.busy() and not self._shutdown_started:
            self._shutdown_started=True
            def done(ok):
                if not ok:failed(RuntimeError('Runtime shutdown could not be verified.'));return
                self.closed=True;self._unsubscribe();self.runner.shutdown();self.root.destroy()
            def failed(exc):
                self._restore_after_failed_close(exc)
            self.runner.submit('shutdown',self.services.finalize,done,failed)
        elif not self.closing and self._polling:
            self._ticks += 1
            now = time.monotonic()
            # 테마는 포커스 복귀 시에도 동기화하므로 백그라운드 조회는 낮은 주기로.
            if now >= self._next_theme_at:
                self._next_theme_at = now + 60.0
                self.sync_theme()
            # 상태 검사는 Docker CLI / PowerShell subprocess를 발생시킵니다.
            # 유휴 중 60초마다 확인하고 버튼으로는 언제든 즉시 새로고침합니다.
            # 최소화된 창은 아무도 보지 않으므로 미뤘다가, 복원된 첫 틱에 한다.
            if now >= self._next_health_at and not self._minimized():
                self._next_health_at = now + 60.0
                self.refresh_health()
            session = self.agent_session
            if session is not None:
                if (self.agent_panel is not None and now >= self._next_files_at
                        and not self._minimized()):
                    self._next_files_at = now + self.AGENT_FILES_SECONDS
                    self.agent_panel.refresh_files()
                # Agent 진행 중에는 100ms 지연을 유지; 중복 제출은 TaskRunner가 억제.
                self.runner.submit('agent.poll',session.poll_once,lambda _:None,
                                   lambda exc:self.log(str(exc),level='error'),mutate=False)
        if not self.closed:
            self._timer = self.root.after(self._tick_interval(), self._tick)

    #: Agent 가 만든 파일이 작업 폴더 목록에 나타나는 간격(초).
    AGENT_FILES_SECONDS = 2.0

    #: 최소화된 창의 유휴 틱. 작업 진행 이벤트는 그대로 쌓였다가 1초 안에 반영된다.
    MINIMIZED_TICK_MS = 1000

    def _minimized(self):
        try:
            return self.root.state() == 'iconic'
        except Exception:
            return False

    def _tick_interval(self):
        # GUI를 닫는 도중에는 지연 없이 작업 종료를 확인합니다.
        if self.closing:
            return 50
        if self.agent_session is not None:
            return 100
        return self.MINIMIZED_TICK_MS if self._minimized() else 250

    def run(self):
        self.root.mainloop()
