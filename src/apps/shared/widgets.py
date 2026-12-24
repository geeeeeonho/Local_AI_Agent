"""Small persistent Tk building blocks; no runtime calls."""
import tkinter as tk
from tkinter import ttk

from .themes import ThemeController, themed
from core.window_size import (MINIMUM_SIZE, PREFERRED_SIZE,
                              centred_geometry, fitted_size)


def theme(root, name='light'):
    controller = getattr(root, '_localai_theme', None)
    if controller is None:
        calm_combobox_wheel(root)
        return ThemeController(root, name)
    controller.apply(name)
    return controller


WHEEL_SEQUENCES = ('<MouseWheel>', '<Button-4>', '<Button-5>')


def calm_combobox_wheel(root):
    """콤보박스는 클릭해서 고를 때만 값이 바뀌게 한다.

    Tk 기본값은 포인터 아래 콤보박스가 휠을 받아 값을 차례로 넘긴다. 페이지를 휠로 내리다 포인터가
    모델 선택 칸을 지나가면 고른 모델이 몰래 바뀌었다. 클래스 바인딩을 '아무것도 하지 않음'으로 바꾸고,
    페이지 스크롤은 ScrollArea가 콤보박스에 직접 단 바인딩(클래스보다 먼저 실행)이 맡는다.
    펼친 목록(팝다운 Listbox)의 휠 스크롤은 다른 클래스라 그대로 된다.
    """
    for sequence in WHEEL_SEQUENCES:
        root.bind_class('TCombobox', sequence, lambda _event: 'break')


def wheel_units(event):
    """휠 한 칸을 스크롤 단위로(음수는 위로). Windows/macOS는 delta, X11은 Button-4/5."""
    if getattr(event, 'num', None) == 4:
        return -3
    if getattr(event, 'num', None) == 5:
        return 3
    delta = int(getattr(event, 'delta', 0) or 0)
    if not delta:
        return 0
    return -max(1, abs(delta) // 120) * (1 if delta > 0 else -1)


def opening_geometry(root, preferred=PREFERRED_SIZE):
    """Where and how big to open, for the screen this root is on."""
    screen = (root.winfo_screenwidth(), root.winfo_screenheight())
    minimum = tuple(root.minsize()) or MINIMUM_SIZE
    return centred_geometry(fitted_size(screen, preferred, minimum), screen)


def wrap_to_parent(label, *, inset=40, minimum=280):
    """Re-wrap a label to the width it actually has.

    Every wraplength in this UI was a fixed pixel count (660, 740, 760, 780,
    900) chosen for a wide window. Narrower than that and the text is simply
    cut off mid-sentence, which is how explanations of what a button will do
    went missing exactly on the screens where there was least room.
    """
    def resize(event):
        width = max(minimum, event.width - inset)
        if abs(int(label.cget('wraplength') or 0) - width) > 8:
            label.configure(wraplength=width)
    label.master.bind('<Configure>', resize, add='+')
    return label


class ResponsiveGrid:
    """Cards that sit side by side when the width allows, one per row when not.

    ``STEPS`` lists the column counts this grid may use, widest first. A count
    is chosen only when every column still gets ``MIN_COLUMN_WIDTH``; a step
    that is skipped (three, say) never squeezes cards that only fit two
    legibly. Slots are re-gridded on resize, never recreated, so the widgets
    and variables inside them survive.
    """

    STEPS = (2, 1)
    MIN_COLUMN_WIDTH = 320

    @classmethod
    def columns_for_width(cls, width):
        width = int(width)
        for columns in cls.STEPS:
            if width >= columns * cls.MIN_COLUMN_WIDTH:
                return columns
        return 1

    def __init__(self, parent, *, slot_padding=(3, 3)):
        self.parent = parent
        self.frame = ttk.Frame(parent)
        self.frame.pack(fill='x')
        self.slots = []
        self.columns = 0
        self._placed = 0
        self._slot_padding = slot_padding
        # Bind to our own frame, not to a persistent parent: a grid that is
        # destroyed and rebuilt must not leave a callback on its parent.
        self.frame.bind('<Configure>', self._resize, add='+')

    def add(self):
        slot = ttk.Frame(self.frame, padding=self._slot_padding)
        self.slots.append(slot)
        self.reflow()
        return slot

    def _resize(self, event):
        self.reflow(event.width)

    def reflow(self, width=None):
        if width is None:
            width = self.frame.winfo_width()
        columns = self.columns_for_width(width)
        if columns == self.columns and self._placed == len(self.slots):
            return
        self.columns, self._placed = columns, len(self.slots)
        for slot in self.slots:
            slot.grid_forget()
        for column in range(max(self.STEPS)):
            used = column < columns
            # Equal widths among the columns in use; an unused column must not
            # join the group, or it would be given a share of the width.
            self.frame.columnconfigure(column, weight=int(used), minsize=0,
                                       uniform='slot' if used else '')
        for index, slot in enumerate(self.slots):
            slot.grid(row=index // columns, column=index % columns,
                      sticky='nsew', padx=2, pady=2)


def heading(parent, title, description, kind=None):
    title_style = kind + '.Title.TLabel' if kind else 'Title.TLabel'
    ttk.Label(parent,text=title,style=title_style).pack(anchor='w',pady=(0,3))
    text=ttk.Label(parent,text=description,style='Muted.TLabel',wraplength=760,justify='left')
    text.pack(anchor='w',pady=(0,9));wrap_to_parent(text)


def note(parent, text, *, side='top'):
    label=ttk.Label(parent,text=text,style='Muted.TLabel',wraplength=780,justify='left')
    label.pack(anchor='w',pady=(3,7),side=side,fill='x')
    return wrap_to_parent(label)


def status_line(parent, variable, *, side='top'):
    """One always-visible line saying what state this page is in and what to do.

    Readiness used to be signalled only by a button losing its disabled look,
    which nobody watches for, and the explanation only appeared inside a log
    box further down the page. This says it in words, in place, from the moment
    the page opens - and carries the button for whatever it is telling the user
    to do, because "모델 화면에서 받으세요" with no way there is a dead end.
    """
    frame = ttk.Frame(parent)
    frame.pack(fill='x', pady=(0, 10), side=side)
    label = ttk.Label(frame, textvariable=variable, style='Waiting.Status.TLabel',
                      wraplength=780, justify='left')
    label.pack(anchor='w', fill='x', side='left', expand=True)
    label.action = ttk.Button(frame)
    wrap_to_parent(label, inset=200)
    return label


def stage_badge(row):
    """진행 줄 맨 앞에 붙는 단계 표시('파일 2/5 · 2/4 단계 · 구간 번역'). show_steps가 채우고 숨긴다."""
    return ttk.Label(row, text='', style='Stage.TLabel')


def show_steps(badge, snapshot, extra=''):
    """여러 단계 작업의 진행(core.progress.Snapshot)을 진행 줄에 그린다.

    badge(stage_badge)에는 단계 번호·이름, 돌려주는 글은 막대 옆 설명('전체 41% · 45/120 구간 · 약 3분 남음')이다.
    막대 값(전체 %)은 부르는 쪽이 snapshot.overall로 맞춘다(화면마다 막대 변수가 달라서).
    snapshot이 None이면 단계 표시를 숨기고 빈 글을 돌려준다(단계가 없는 예전 진행 표시)."""
    if snapshot is None:
        if badge.winfo_manager():
            badge.pack_forget()
        return ''
    badge.configure(text=snapshot.headline())
    if not badge.winfo_manager():
        others = [child for child in badge.master.pack_slaves() if child is not badge]
        badge.pack(side='left', padx=(0, 8), **({'before': others[0]} if others else {}))
    parts = ['전체 %d%%' % snapshot.percent, snapshot.detail_text(), extra]
    text = ' · '.join(part for part in parts if part)
    return text if len(text) <= 90 else text[:89] + '…'     # 긴 파일 이름이 막대를 밀어내지 않게


def finished_level(state, level='info'):
    """상태 줄을 'Ready'로 바꾸며 기록에도 남기는 말은 사용자가 시작한 작업이 끝났다는 뜻이다.
    오류·경고로 지정한 줄은 그대로 두고, 나머지는 기록에서 성공색('success')으로 보이게 한다."""
    return 'success' if state == 'Ready' and level == 'info' else level


def set_status(label, state, text, action=None):
    """Recolour the line, set its words, and offer the way out it names.

    ``action`` is ``(label, callback)`` or ``None``.
    """
    label.configure(style=state + '.Status.TLabel')
    variable = label.cget('textvariable')
    if variable:
        label.setvar(variable, text)
    button = getattr(label, 'action', None)
    if button is None:
        return
    if action is None:
        if button.winfo_ismapped():
            button.pack_forget()
        return
    text, command = action
    button.configure(text=text, command=command, style='Accent.TButton')
    if not button.winfo_ismapped():
        button.pack(side='right', padx=(12, 0))


def text_box(parent, *, height=8, expand=True, side='top', place=True, scroll=False):
    """A read-only box.

    ``expand=False`` keeps its requested height instead of competing with the
    other expanding widget on the page - two boxes both asking left the model
    detail box 26 pixels tall, under two lines, at any window size.
    ``place=False`` returns it unplaced, for a parent laid out with grid.
    ``scroll=True`` puts a vertical scroll bar beside it (the box is still what
    is returned); long reviews and glossaries otherwise gave no hint that more
    text was below.
    """
    holder=parent
    if scroll and place:
        holder=ttk.Frame(parent)
        holder.pack(fill='both' if expand else 'x',expand=expand,pady=(8,0),side=side)
    box=themed(tk.Text(holder,height=height,
                relief='flat',font=('Consolas',10),padx=12,pady=10,wrap='word'),
               background='surface', foreground='fg', insertbackground='fg',
               highlightbackground='border', highlightcolor='chat',
               selectbackground='selected', selectforeground='fg')
    if holder is not parent:
        bar=ttk.Scrollbar(holder,orient='vertical',command=box.yview)
        box.configure(yscrollcommand=bar.set)
        bar.pack(side='right',fill='y')
        box.pack(side='left',fill='both',expand=True)
    elif place:
        box.pack(fill='both' if expand else 'x',expand=expand,pady=(8,0),side=side)
    box.configure(state='disabled')
    return box


def set_text(box, text):
    box.configure(state='normal');box.delete('1.0','end');box.insert('end',str(text));box.configure(state='disabled')


def watch_text_edits(box, callback):
    """Call ``callback`` after every edit of an input Text box.

    ``<KeyRelease>`` missed text pasted or cut with the mouse/context menu, so
    a glossary filled that way was never saved. Tk's ``<<Modified>>`` fires on
    any change but only once until the flag is cleared, so it is cleared here
    (which fires the event again with the flag off - ignored).
    """
    box.edit_modified(False)
    def changed(_event):
        if box.edit_modified():
            box.edit_modified(False)
            callback()
    box.bind('<<Modified>>', changed, add='+')


class PanelHost:
    """Compatibility host for existing Presenter panels, inside one persistent view.

    ``show``/``hide`` are injected because the host lives in pages laid out two
    different ways, and asking pack to place a frame inside a grid-managed
    parent is a Tk error, not a layout quirk.
    """
    def __init__(self,parent,*,show=None,hide=None):
        self.frame=themed(tk.Frame(parent), background='bg')
        self._current=None
        self._covered=[]
        self._show=show if show is not None else (
            lambda frame: frame.pack(fill='both',expand=True,pady=(12,0)))
        self._hide=hide if hide is not None else (lambda frame: frame.pack_forget())

    def replace(self, builder):
        # Claim layout space only once there is a panel to show; an empty host
        # used to take half the page before a session or action existed.
        if not self.frame.winfo_ismapped():
            self._show(self.frame)
        self._drop_covered()
        if self._current is not None:
            hook=getattr(self._current,'on_destroy',None)
            if callable(hook): hook()
            self._current.destroy()
            self._current=None
        return self._place(builder)

    def cover(self, builder):
        """Show a question over the current panel without destroying it.

        An Agent approval arrives in the middle of a conversation. ``replace``
        would destroy the conversation the answer has to return to.
        """
        if not self.frame.winfo_ismapped():
            self._show(self.frame)
        if self._current is not None:
            self._current.frame.pack_forget()
            self._covered.append(self._current)
            self._current=None
        return self._place(builder)

    def uncover(self, panel):
        """Take ``panel`` down and bring back the panel it covered.

        Does nothing once something else has replaced ``panel``.
        """
        if self._current is not panel or not self._covered:
            return
        panel.destroy()
        self._current=self._covered.pop()
        self._current.pack(fill='both',expand=True)

    def _drop_covered(self):
        while self._covered:
            panel=self._covered.pop()
            hook=getattr(panel,'on_destroy',None)
            if callable(hook): hook()
            panel.destroy()

    def _place(self, builder):
        panel=builder(self.frame)
        panel.pack(fill='both',expand=True)
        self._current=panel
        controller = getattr(self.frame.winfo_toplevel(), '_localai_theme', None)
        if controller is not None:
            controller.refresh(self.frame)
        return panel

    def clear(self):
        """Drop the current panel and give the layout space back.

        A cancelled or failed Agent start used to leave the wizard's own
        "준비 중..." progress screen on the page with nothing left to finish it,
        which is indistinguishable from a hang.
        """
        try: self._drop_covered()
        except Exception: pass
        if self._current is not None:
            hook=getattr(self._current,'on_destroy',None)
            if callable(hook):
                try: hook()
                except Exception: pass
            try: self._current.destroy()
            except Exception: pass
            self._current=None
        if self.frame.winfo_ismapped():
            self._hide(self.frame)


class Disclosure:
    """Reusable progressive-disclosure panel for secondary controls.

    All child widgets are built once and retained while collapsed; forms keep
    their values, bindings and validation. A hidden option is still reachable
    through a keyboard-focusable button.
    """
    def __init__(self, parent, title, *, expanded=False):
        self.title = title
        self.frame = ttk.Frame(parent)
        self.frame.pack(fill='x', pady=(2, 5))
        self.button = ttk.Button(
            self.frame, style='Manage.Details.TButton', command=self.toggle)
        self.button.pack(anchor='w', fill='x')
        self.body = ttk.Frame(self.frame, padding=(8, 5, 4, 8))
        self.expanded = not expanded
        self.set_expanded(expanded)

    def set_expanded(self, expanded):
        expanded = bool(expanded)
        if self.expanded != expanded:
            if expanded:
                self.body.pack(fill='x')
            else:
                self.body.pack_forget()
        self.expanded = expanded
        self.button.configure(
            text=('▼  ' if expanded else '▶  ') +
                 self.title + (' 접기' if expanded else ' 펼치기'))

    def toggle(self):
        self.set_expanded(not self.expanded)


class FoldSection:
    """접을 수 있는 구획. 모양은 기존 LabelFrame 그대로이고, 제목 자리에 ▼/▶ 단추를 둔다.

    내용은 body에 넣는다. 접으면 body만 pack_forget으로 숨기므로 입력값·변수·바인딩은 그대로다.
    단추는 키보드로도 누를 수 있다(Tab → Space).
    """
    def __init__(self, parent, title, *, key='', expanded=True, padding=12, on_change=None, pady=(0, 8),
                 place=True):
        self.title, self.key = title, key
        self._on_change = on_change
        self._pad = padding
        self.button = ttk.Button(parent, style='Fold.TButton', command=self.toggle, takefocus=True)
        self.frame = ttk.LabelFrame(parent, labelwidget=self.button, padding=self._padding(True))
        if place:                   # place=False: 부르는 쪽이 배치한다(SideBySide 등)
            self.frame.pack(fill='x', pady=pady)
        self.body = ttk.Frame(self.frame)
        # 내용을 모두 빼면 Tk는 틀의 크기를 다시 계산하지 않는다(펼쳤을 때 크기로 남거나, 처음부터
        # 접힌 틀은 제목까지 잘린다). 접힌 동안에는 1픽셀짜리 자리 표시를 넣어 크기를 다시 맞추게 한다.
        self._stub = ttk.Frame(self.frame, height=1)
        self.expanded = not expanded
        self.set_expanded(expanded, notify=False)

    def set_expanded(self, expanded, *, notify=True):
        expanded = bool(expanded)
        changed = expanded != self.expanded
        if changed:
            if expanded:
                self._stub.pack_forget()
                self.body.pack(fill='both', expand=True)
            else:
                self.body.pack_forget()
                self._stub.pack(fill='x')
            self.frame.configure(padding=self._padding(expanded))
        self.expanded = expanded
        self.button.configure(text=('▼ ' if expanded else '▶ ') + self.title)
        if changed and notify and self._on_change:
            self._on_change(self)

    def _padding(self, expanded):
        # 접힌 구획은 제목 한 줄 높이만 차지한다.
        pad = self._pad
        return (pad, 4, pad, pad) if expanded else (pad, 0, pad, 2)

    def toggle(self):
        self.set_expanded(not self.expanded)

    def set_title(self, title):
        self.title = title
        self.button.configure(text=('▼ ' if self.expanded else '▶ ') + title)


class StepSection(FoldSection):
    """차례로 이어지는 작업의 한 단계: [번호] ▼ 제목 — 지금 고른 내용. 테두리 하나가 한 단계다.

    구획 제목만으로는 어느 것이 서로 고르는 것이고 어느 것이 다음 단계인지 보이지 않았다. 번호로 순서를,
    제목 옆 글(set_hint)로 그 단계에서 할 일이나 이미 고른 값을 말해, 접어 두어도 무엇이 정해졌는지 보인다.
    number가 없으면 순서에 들지 않는 구획(선택 사항·결과)이다.
    """
    def __init__(self, parent, title, *, number=None, hint='', key='', expanded=True, on_change=None):
        self.title, self.key, self._on_change = title, key, on_change
        self.frame = ttk.Frame(parent, style='Step.TFrame', padding=self._padding(True))
        self.frame.pack(fill='x', pady=(0, 10))
        self.head = ttk.Frame(self.frame)
        self.head.pack(fill='x')
        if number is not None:
            ttk.Label(self.head, text=str(number), style='Step.TLabel').pack(side='left', padx=(0, 6))
        self.button = ttk.Button(self.head, style='Step.TButton', command=self.toggle, takefocus=True)
        self.button.pack(side='left')
        self._hint = ttk.Label(self.head, text=hint, style='Muted.TLabel')
        self._hint.pack(side='left', padx=(8, 0))
        self.body = ttk.Frame(self.frame, padding=(0, 8, 0, 0))
        self._stub = ttk.Frame(self.frame, height=1)
        self.expanded = not expanded
        self.set_expanded(expanded, notify=False)

    def _padding(self, expanded):
        return (12, 8, 12, 12) if expanded else (12, 8, 12, 6)

    def set_hint(self, text, *, needed=False):
        """제목 옆 글. needed=True면 아직 사용자가 골라야 할 것이 있다는 뜻으로 강조한다."""
        self._hint.configure(text=text if len(text) <= 80 else text[:79] + '…',
                             style='Mode.TLabel' if needed else 'Muted.TLabel')


class OptionList:
    """켜고 끄는 선택지 묶음. 넓으면 두 줄로 나란히, 긴 설명은 [설명]을 눌렀을 때만 펼친다.

    모든 선택지 아래에 두세 줄짜리 설명을 늘 보여 주면 정작 무엇을 켤 수 있는지 한눈에 들어오지 않았다.
    만들 때의 값을 기본값으로 기억해, changed_text()가 사용자가 바꾼 항목만 말한다.
    """
    def __init__(self):
        self._defaults = []

    def watch(self, text, variable):
        self._defaults.append((text, variable, variable.get()))

    def group(self, parent, title=''):
        if title:
            ttk.Label(parent, text=title, style='Mode.TLabel').pack(anchor='w', pady=(8, 0))
        return ResponsiveGrid(parent, slot_padding=(0, 0))

    def add(self, grid, text, variable, detail, *, watch=True):
        if watch:
            self.watch(text, variable)
        slot = grid.add()
        row = ttk.Frame(slot)
        row.pack(fill='x')
        ttk.Checkbutton(row, text=text, variable=variable).pack(side='left')
        label = ttk.Label(slot, text=detail, style='Muted.TLabel', justify='left', wraplength=300)
        wrap_to_parent(label, inset=40, minimum=220)

        def toggle():
            shown = bool(label.winfo_manager())
            label.pack_forget() if shown else label.pack(anchor='w', padx=(26, 0), pady=(0, 4))
            button.configure(text='설명 ▾' if shown else '설명 ▴')
        button = ttk.Button(row, text='설명 ▾', style='Help.TButton', command=toggle)
        button.pack(side='left', padx=(4, 0))

    def variables(self):
        return [variable for _text, variable, _default in self._defaults]

    def enabled_text(self):
        return ' · '.join(text for text, variable, _default in self._defaults if variable.get()) or '하지 않음'

    def changed_text(self):
        changed = [text for text, variable, default in self._defaults if variable.get() != default]
        return '바꾼 항목 %d개: %s' % (len(changed), ', '.join(changed)) if changed else '기본값 그대로 써도 됩니다'


class FieldGrid(ResponsiveGrid):
    """이름을 위에 둔 입력 칸들. 창 폭에 따라 한 줄에 네 칸 · 두 칸 · 한 칸."""
    STEPS = (4, 2, 1)
    MIN_COLUMN_WIDTH = 170

    def choice(self, title, variable, values):
        slot = self.add()
        ttk.Label(slot, text=title, style='Muted.TLabel').pack(anchor='w')
        ttk.Combobox(slot, textvariable=variable, values=values, state='readonly', width=10).pack(
            fill='x', pady=(2, 0))


class FoldGroup:
    """한 화면의 접는 구획들. 처음 상태와 달라진 구획만 'a,+b' 글로 저장하고 다시 적용한다.

    'a'는 처음에 펼쳐져 있던 구획을 접은 것, '+b'는 처음에 접혀 있던 구획을 펼친 것이다.
    """
    def __init__(self, on_change=None):
        self.sections = {}
        self._on_change = on_change
        self._closed = set()            # 처음에 접혀 있는 구획
        self._separate = set()          # 펼침 상태를 다른 설정('advanced')으로 저장하는 구획

    def _register(self, section, expanded):
        self.sections[section.key] = section
        if not expanded:
            self._closed.add(section.key)
        return section

    def add(self, parent, key, title, *, expanded=True, **options):
        return self._register(FoldSection(parent, title, key=key, expanded=expanded, on_change=self._changed,
                                          **options), expanded)

    def step(self, parent, key, title, *, expanded=True, separate=False, **options):
        if separate:
            self._separate.add(key)
        return self._register(StepSection(parent, title, key=key, expanded=expanded, on_change=self._changed,
                                          **options), expanded)

    def _changed(self, _section):
        if self._on_change:
            self._on_change()

    def folded_text(self):
        return ','.join(('+' if section.expanded else '') + key for key, section in self.sections.items()
                        if section.expanded == (key in self._closed) and key not in self._separate)

    def apply(self, text):
        saved = {part.strip() for part in str(text or '').split(',') if part.strip()}
        for key, section in self.sections.items():
            if key not in self._separate:
                section.set_expanded('+' + key in saved if key in self._closed else key not in saved, notify=False)

    def set_all(self, expanded):
        for section in self.sections.values():
            section.set_expanded(expanded, notify=False)
        self._changed(None)


class SideBySide:
    """구획 두 개를 좌우로 반씩 나란히. 폭이 min_width보다 좁아지면 위아래로 쌓는다(위젯은 다시 만들지 않는다).

    grid로 나란히 두면, 줄바꿈 글(wrap_to_parent)이 받은 폭에 맞춰 원하는 폭이 커지고 그 폭이 다시
    칸을 넓혀 서로 겹쳤다. 넓을 때는 폭을 정확히 반으로 정해 두고(place) 높이만 더 큰 쪽에 맞춘다.
    """
    def __init__(self, parent, *, min_width=900, gap=12, pady=(0, 8)):
        self.frame = ttk.Frame(parent, height=1)
        self.frame.pack(fill='x', pady=pady)
        self.frame.columnconfigure(0, weight=1)
        self.min_width, self.gap = min_width, gap
        self.items, self.wide = [], None
        self.hidden = set()
        self.frame.bind('<Configure>', lambda event: self.layout(event.width), add='+')

    def show(self, widget, visible=True):
        """구획 하나를 숨기거나 다시 보인다. 남은 구획이 폭을 나눠 쓴다(하나면 전체 폭)."""
        if (widget not in self.hidden) == bool(visible):
            return
        if visible:
            self.hidden.discard(widget)
        else:
            self.hidden.add(widget)
            widget.place_forget(); widget.grid_forget()
        self.layout(self.frame.winfo_width(), force=True)

    def add(self, widget):
        self.items.append(widget)
        widget.bind('<Configure>', lambda _event: self._fit_height(), add='+')
        self.layout(self.frame.winfo_width(), force=True)
        return widget

    def _fit_height(self):
        if self.wide:
            height = max((widget.winfo_reqheight() for widget in self._shown()), default=1)
            if int(self.frame.cget('height') or 0) != height:
                self.frame.configure(height=height)

    def _shown(self):
        return [widget for widget in self.items if widget not in self.hidden]

    def layout(self, width, force=False):
        wide = width >= self.min_width
        if wide == self.wide and not force:
            return
        self.wide = wide
        shown = self._shown()
        half = self.gap // 2 if len(shown) > 1 else 0
        for index, widget in enumerate(shown):
            if wide:
                widget.grid_forget()
                widget.place(in_=self.frame, relx=index / len(shown), x=half if index else 0, y=0,
                             relwidth=1.0 / len(shown), width=-half)
            else:
                widget.place_forget()
                widget.grid(row=index, column=0, sticky='new',
                            pady=(0, self.gap) if index + 1 < len(shown) else 0)
        if wide:
            self._fit_height()


class ScrollArea:
    """Keep static forms/actions reachable on small screens and high-DPI text.

    Mouse-wheel handlers are local to this view (never bind_all), while entry
    focus automatically brings the focused control into the visible viewport.
    """
    def __init__(self, parent, *, place=True):
        self.frame = ttk.Frame(parent)
        # An outer ScrollArea must not bind wheel handlers into nested areas.
        self.frame._localai_scroll_owner = self
        # ``place=False`` leaves the frame for a grid-managed parent to position;
        # packing into one is a Tk error, not a layout preference.
        if place:
            self.frame.pack(fill='both', expand=True)
        self.canvas = themed(tk.Canvas(self.frame, highlightthickness=0, width=1, height=1),
                             background='bg')
        self.bar = ttk.Scrollbar(self.frame, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.body = ttk.Frame(self.canvas, padding=(0, 0, 10, 0))
        self._item = self.canvas.create_window(0, 0, window=self.body, anchor='nw')
        self._bound = set()
        self.body.bind('<Configure>', self._content_size, add='+')
        self.canvas.bind('<Configure>', self._canvas_size, add='+')

    def _content_size(self, event):
        self.canvas.configure(scrollregion=self.canvas.bbox('all'))

    def _canvas_size(self, event):
        self.canvas.itemconfigure(self._item, width=event.width)

    def _wheel(self, event):
        units = wheel_units(event)
        if not units or self.canvas.yview() == (0.0, 1.0):
            return
        self.canvas.yview_scroll(units, 'units')
        return 'break'

    def _chain(self, event):
        """스스로 스크롤하는 칸(표·글 상자) 위의 휠: 칸이 더 갈 수 있으면 칸이, 끝에 닿았으면 페이지가 움직인다.

        예전에는 칸 위에서는 페이지가 전혀 움직이지 않아, 작은 용어 표 위에 포인터가 있으면
        아래 단추로 내려갈 수 없었다.
        """
        units = wheel_units(event)
        try:
            first, last = (float(value) for value in event.widget.yview())
        except (AttributeError, tk.TclError, TypeError, ValueError):
            return None
        if (units < 0 and first > 0.0) or (units > 0 and last < 1.0):
            return None                    # 칸 자신의 클래스 바인딩이 스크롤한다
        return self._wheel(event)

    def _focus(self, event):
        control = event.widget
        top = control.winfo_rooty() - self.canvas.winfo_rooty()
        bottom = top + control.winfo_height()
        height = self.canvas.winfo_height()
        offset = top if top < 0 else bottom - height if bottom > height else 0
        if offset:
            total = max(1, self.body.winfo_height())
            self.canvas.yview_moveto((self.canvas.canvasy(0) + offset) / total)

    #: Widgets that scroll themselves. The page takes the wheel only once they
    #: reach their end (see ``_chain``). Comboboxes are not among them: their
    #: wheel never changes the value (``calm_combobox_wheel``) and scrolls the page.
    SELF_SCROLLING = (ttk.Treeview, tk.Text, tk.Listbox)

    #: Only controls that need keyboard focus assistance may auto-scroll.
    #: Buttons/checkbuttons are intentionally excluded: a mouse click giving a
    #: button focus must not drag the whole Chat/Setup page down underneath the
    #: pointer.
    FOCUS_SCROLLING = (
        ttk.Entry, ttk.Combobox, ttk.Treeview,
        tk.Entry, tk.Text, tk.Listbox,
    )

    def bind_content(self):
        """(Re)bind wheel and focus handling for everything now in this area.

        This is called again after content is rebuilt - the model catalogue
        redraws its rows on every refresh - and it used to add another handler
        each time with ``add='+'``, so one notch of the wheel eventually
        scrolled several pages at once.
        """
        bound = self._bound
        def visit(widget):
            if widget is not self.canvas and getattr(
                    widget, '_localai_scroll_owner', self) is not self:
                return
            key = str(widget)
            if key not in bound:
                bound.add(key)
                handler = self._chain if isinstance(widget, self.SELF_SCROLLING) else self._wheel
                for sequence in WHEEL_SEQUENCES:
                    widget.bind(sequence, handler, add='+')
                if isinstance(widget, self.FOCUS_SCROLLING):
                    widget.bind('<FocusIn>', self._focus, add='+')
            for child in widget.winfo_children():
                visit(child)
        # Widgets destroyed since the last pass must not keep their names alive.
        alive = set()
        def collect(widget):
            if widget is not self.canvas and getattr(
                    widget, '_localai_scroll_owner', self) is not self:
                return
            alive.add(str(widget))
            for child in widget.winfo_children():
                collect(child)
        collect(self.canvas)
        bound &= alive
        visit(self.canvas)
