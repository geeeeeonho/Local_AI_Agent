"""Studio Tools: 부가 기능 목록에서 하나를 골라 연다.

도구를 추가할 때는 TOOLS에 (키, 이름, 설명, 화면 builder, 열 때 할 일) 한 줄을 더한다.
목록 카드(넓으면 2열)와 도구 화면 맨 위의 도구 바꾸기 목록은 모두 TOOLS에서 만들어진다.
builder(frame, w, toolbar)는 화면 본문을 frame에, 실행 버튼을 맨 위 줄의 toolbar에 만든다.
(버튼을 '← 도구 목록'과 같은 줄에 두어 작은 창에서 본문이 쓸 높이를 늘린다.)
각 도구 화면은 처음 열 때 한 번만 만든다.
"""
from dataclasses import dataclass
from typing import Callable
import tkinter as tk
from tkinter import ttk, font as tkfont
from . import translation_view, subtitle_view, calendar_view, reminder_view
from .widgets import ResponsiveGrid, ScrollArea, wrap_to_parent


@dataclass(frozen=True)
class Tool:
    key: str
    title: str
    description: str
    build: Callable
    on_open: str = ''           # 창(DesktopWindow) 메서드 이름


TOOLS = (
    Tool('translate', '파일 번역',
         '로컬 모델로 TXT·JSON·Markdown·자막·HTML·EPUB을 구조를 지키며 번역합니다. '
         '고정 용어집, 이어하기, 진행률 표시를 지원합니다.',
         translation_view.build, 'translation_opened'),
    Tool('subtitles', '자막 만들기',
         '영상·MP3·WAV 등의 말소리를 이 PC에서 받아 적어 SRT·WebVTT 자막을 만듭니다. '
         '자막 규칙(2줄·줄 길이·표시 시간)을 지키고, 번역 자막도 함께 만들 수 있습니다.',
         subtitle_view.build, 'subtitles_opened'),
    Tool('calendar', '일정·할 일',
         '로컬 일정과 할 일 등록·수정·삭제, 반복 일정 및 알림 시간을 관리합니다. '
         '인터넷이나 AI 모델 없이 사용할 수 있습니다.',
         calendar_view.build, 'refresh_calendar_tool'),
    Tool('reminders', '알림·리마인더',
         '개인 계정의 알림 프로세스를 실행하고 로그인 자동 실행을 설정합니다. '
         '별도 프로세스로 동작해 Studio 종료 후에도 알림을 표시합니다.',
         reminder_view.build, 'refresh_reminders_tool'),
)


def build(parent, w):
    w.tool_frames, w.tool_toolbars, w.current_tool = {}, {}, None
    # 페이지 제목 아래 설명 줄: 도구를 연 동안에는 숨겨 작은 창에서 본문 높이를 확보한다.
    labels = [child for child in parent.winfo_children() if isinstance(child, ttk.Label)]
    w.tools_description = labels[1] if len(labels) > 1 else None
    hub_scroll = ScrollArea(parent)
    hub = hub_scroll.body
    w.tool_hub, w.tool_area = hub_scroll.frame, ttk.Frame(parent)
    w.page_scrolls['tools.hub'] = hub_scroll
    ttk.Label(hub, text='사용할 도구를 선택하세요.', style='Section.TLabel').pack(anchor='w', pady=(0, 10))
    # 넓은 창에서는 두 개씩 나란히 놓아 네 도구가 스크롤 없이 한눈에 보이게 한다.
    grid = ResponsiveGrid(hub, slot_padding=(0, 0))
    w.tool_cards = {}
    for tool in TOOLS:
        card = ttk.Frame(grid.add(), style='Manage.Card.TFrame', padding=11)
        card.pack(fill='both', expand=True)
        head = ttk.Frame(card, style='Manage.CardBody.TFrame'); head.pack(fill='x')
        title = ttk.Label(head, text=tool.title, style='Manage.Card.TLabel',
                          font=('Segoe UI', 12, 'bold'))
        title.pack(side='left', anchor='w')
        # 열기 단추는 제목 줄에: 카드마다 단추 한 줄만큼 높이가 줄어든다.
        ttk.Button(head, text='열기', style='Accent.TButton',
                   command=lambda key=tool.key: w.open_tool(key)).pack(side='right')
        text = ttk.Label(card, text=tool.description, style='Manage.CardMuted.TLabel',
                         justify='left', wraplength=600)
        text.pack(anchor='w', fill='x', pady=(6, 0)); wrap_to_parent(text, inset=30, minimum=160)
        # 카드 어디를 눌러도 연다(단추는 키보드·스크린리더용으로 그대로 둔다).
        for widget in (card, head, title, text):
            widget.configure(cursor='hand2')
            widget.bind('<Button-1>', lambda _event, key=tool.key: w.open_tool(key), add='+')
        w.tool_cards[tool.key] = card

    hub_scroll.bind_content()
    top = ttk.Frame(w.tool_area); top.pack(fill='x', pady=(0, 6))
    ttk.Button(top, text='← 도구 목록', command=w.show_tool_hub).pack(side='left')
    # 도구 이름 자리가 곧 도구 바꾸기 목록: 목록으로 돌아가지 않고 다른 도구로 옮긴다.
    w.tool_choice = tk.StringVar(master=w.root, value='')
    w.tool_title = ttk.Combobox(top, textvariable=w.tool_choice, state='readonly',
                                values=[tool.title for tool in TOOLS],
                                width=_title_chars(top))
    w.tool_title.pack(side='left', padx=(8, 6))
    w.tool_title.bind('<<ComboboxSelected>>', lambda _event: w.switch_tool(w.tool_choice.get()), add='+')
    w.tool_top = top
    w.tool_body = ttk.Frame(w.tool_area); w.tool_body.pack(fill='both', expand=True)


def _title_chars(widget):
    """Combobox width (in '0' widths) that just fits the longest tool name.

    The width option counts average characters, and a Hangul syllable is about
    twice as wide as '0'; counting letters would leave the box either cutting
    names or taking the room of the tool's own buttons beside it.
    """
    font = tkfont.nametofont('TkDefaultFont')
    try:
        font = tkfont.Font(root=widget, font=ttk.Style(widget).lookup('TCombobox', 'font')
                           or 'TkDefaultFont')
    except tk.TclError:
        pass
    widest = max(font.measure(tool.title) for tool in TOOLS)
    return max(6, -(-widest // max(1, font.measure('0'))))


class ToolsController:
    def open_tool(self, key):
        tool = next(item for item in TOOLS if item.key == key)
        if key not in self.tool_frames:
            frame = ttk.Frame(self.tool_body)
            toolbar = ttk.Frame(self.tool_top)
            tool.build(frame, self, toolbar)
            self.tool_frames[key], self.tool_toolbars[key] = frame, toolbar
        for name, frame in self.tool_frames.items():
            if name != key:
                frame.pack_forget()
                self.tool_toolbars[name].pack_forget()
        self.tool_toolbars[key].pack(side='right')
        self.tool_frames[key].pack(fill='both', expand=True)
        self.tool_choice.set(tool.title)
        self.tool_hub.pack_forget()
        if self.tools_description is not None and self.tools_description.winfo_manager():
            self._tools_description_pack = self.tools_description.pack_info()
            self.tools_description.pack_forget()
        self.tool_area.pack(fill='both', expand=True)
        self.current_tool = key
        if tool.on_open:
            getattr(self, tool.on_open)()

    def switch_tool(self, title):
        """도구 바꾸기 목록에서 고른 이름의 도구를 연다."""
        tool = next((item for item in TOOLS if item.title == title), None)
        if tool is not None and tool.key != self.current_tool:
            self.open_tool(tool.key)

    def show_tool_hub(self):
        self.tool_area.pack_forget()
        self.tool_hub.pack(fill='both', expand=True)
        info = getattr(self, '_tools_description_pack', None)
        if self.tools_description is not None and info and not self.tools_description.winfo_manager():
            info = {key: value for key, value in info.items() if key != 'in'}
            self.tools_description.pack(before=self.tool_hub, **info)
        self.current_tool = None
