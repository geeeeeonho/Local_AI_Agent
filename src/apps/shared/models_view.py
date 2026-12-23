"""One model screen: what loads now, what to get, and what is on disk.

This replaces the split between the retained launcher's "installed model info"
and "model management" menu items. Both answered half a question, so choosing a
model meant reading one screen and typing a tag into another.

Checked means "should exist": check to install, uncheck an installed model to
remove it. This is the only interactive model manager; installation no longer
opens a second selection dialog. Nothing here deletes blob files directly;
Ollama still owns the store.
"""
import tkinter as tk
from tkinter import ttk

from .widgets import (PanelHost, ScrollArea, Disclosure, ResponsiveGrid, set_text,
                      text_box, wrap_to_parent, stage_badge)
from . import speech_models_view


def model_display_name(tag, limit=35):
    """Short readable model name for four-column cards.

    Keep both the model family and the quantization/version suffix in view.
    The exact Ollama tag remains available in the model's expanded details.
    """
    name=str(tag).rsplit('/',1)[-1]
    if len(name) <= limit:
        return name
    suffix=12
    return name[:limit-suffix-1] + '…' + name[-suffix:]


class ModelAccordion:
    """Independently foldable, keyboard-operable section for the model picker.

    Bodies are hidden with pack_forget, never destroyed, so checkboxes keep
    their Tk variables and selections while their section is collapsed.
    """

    def __init__(self, parent, title, *, expanded=False, compact=False,
                 on_change=None):
        self.title = title
        self._expanded = False
        self._on_change = on_change
        self.frame = ttk.Frame(parent)
        self.frame.pack(fill='x', pady=(5, 1))
        style = ('Manage.AccordionSmall.TButton' if compact
                 else 'Manage.Accordion.TButton')
        self.button = ttk.Button(self.frame, style=style, command=self.toggle)
        self.button.pack(fill='x')
        self.body = ttk.Frame(self.frame, padding=(2, 2, 2, 4) if compact else (5, 4, 5, 7))
        self.set_expanded(expanded, notify=False)

    @property
    def expanded(self):
        return self._expanded

    def set_expanded(self, expanded, *, notify=True):
        expanded = bool(expanded)
        changed = expanded != self._expanded
        if changed:
            if expanded:
                self.body.pack(fill='x', pady=(2, 4))
            else:
                self.body.pack_forget()
        self._expanded = expanded
        self.button.configure(text=('▼  ' if expanded else '▶  ') + self.title)
        if changed and notify and self._on_change:
            self._on_change(expanded)

    def toggle(self):
        self.set_expanded(not self._expanded)



class CatalogColumns(ResponsiveGrid):
    """Responsive role-card grid: four peers across when space permits.

    A model tag may be very long, so cards use wrapped labels instead of
    forcing the grid columns wider than the viewport. On narrower windows the
    same widgets move to two or one column (never three).
    """

    STEPS = (4, 2, 1)
    MAX_COLUMNS = 4
    MIN_COLUMN_WIDTH = 240


class MatrixCell:
    """One role x tier cell of the catalogue table. Always shown."""

    expanded = True

    def __init__(self, frame):
        self.frame = self.body = frame

    def set_expanded(self, expanded, *, notify=True):
        """Tier cells do not fold; kept so every catalogue group has the same interface."""


class OptionsRow:
    """A role's alternative models, in a row under it and in the same tier columns.

    The toggle sits in the role's label cell, so opening it never shifts any
    other role's cards sideways; it only adds a row below that role.
    """

    def __init__(self, toggle_parent, body, title, *, expanded=False, on_change=None):
        self.title = title
        self.body = self.frame = body
        self._expanded = None
        self._on_change = on_change
        self.button = ttk.Button(toggle_parent, style='Manage.Toggle.TButton',
                                 command=self.toggle)
        self.button.pack(anchor='w', fill='x', pady=(3, 0))
        self.set_expanded(expanded, notify=False)

    @property
    def expanded(self):
        return bool(self._expanded)

    def set_expanded(self, expanded, *, notify=True):
        expanded = bool(expanded)
        changed = expanded != self._expanded
        if expanded:
            self.body.grid()
        else:
            self.body.grid_remove()
        self._expanded = expanded
        self.button.configure(text=('▼  ' if expanded else '▶  ') + self.title)
        if changed and notify and self._on_change:
            self._on_change(expanded)

    def toggle(self):
        self.set_expanded(not self._expanded)


class CatalogMatrix:
    """Roles as rows and 상/중/하 tiers as columns.

    The previous picker nested role > tier > options in accordions laid out as
    uneven masonry columns, so the same tier of two roles never lined up and
    about thirty fold buttons stood between the user and a comparison. Here
    every tier card is always visible in its column; the only folds left are
    each role's optional alternatives, which open as a row in the same columns.
    """

    TIERS = 3
    ROLE_WIDTH = 170

    def __init__(self, parent, headers):
        self.frame = ttk.Frame(parent)
        self.frame.pack(fill='x')
        self.frame.columnconfigure(0, weight=0, minsize=self.ROLE_WIDTH)
        for column in range(1, self.TIERS + 1):
            self.frame.columnconfigure(column, weight=1, uniform='tier')
        ttk.Label(self.frame, text='역할', style='Muted.TLabel').grid(
            row=0, column=0, sticky='w', padx=(4, 6), pady=(0, 4))
        for column, text in enumerate(headers[:self.TIERS], start=1):
            ttk.Label(self.frame, text=text, style='Section.TLabel').grid(
                row=0, column=column, sticky='w', padx=6, pady=(0, 4))
        self._row = 1
        self.roles = []
        # Per role, the widgets that make up its row (separator, label cell,
        # tier cells), so a filter can take a whole role out and put it back.
        self.row_widgets = []

    def add_role(self, title, detail='', description=''):
        """Rows for one role: separator, its tier cells, and a hidden options row.
        Returns (label cell, {tier number: MatrixCell}, options body)."""
        separator = ttk.Separator(self.frame, orient='horizontal')
        separator.grid(row=self._row, column=0, columnspan=self.TIERS + 1,
                       sticky='ew', pady=(2, 2))
        row = self._row + 1
        label = ttk.Frame(self.frame, padding=(4, 1, 8, 1))
        label.grid(row=row, column=0, sticky='nw')
        heading = ttk.Frame(label)
        heading.pack(anchor='w', fill='x')
        ttk.Label(heading, text=title, style='Section.TLabel').pack(side='left')
        if detail:
            ttk.Label(heading, text=detail, style='Muted.TLabel').pack(side='left', padx=(6, 0))
        if description:
            text = ttk.Label(label, text=description, style='Muted.TLabel',
                             wraplength=self.ROLE_WIDTH - 12, justify='left')
            text.pack(anchor='w', pady=(3, 0))
        cells = {}
        for number in range(1, self.TIERS + 1):
            frame = ttk.Frame(self.frame, padding=(3, 0))
            frame.grid(row=row, column=number, sticky='nsew')
            cells[number] = MatrixCell(frame)
        options = ttk.Frame(self.frame)
        options.grid(row=row + 1, column=1, columnspan=self.TIERS, sticky='ew', pady=(2, 0))
        for column in range(self.TIERS):
            options.columnconfigure(column, weight=1, uniform='option')
        self._row += 3
        self.roles.append(cells)
        self.row_widgets.append([separator, label] + [cell.frame for cell in cells.values()])
        return label, cells, options

    def set_row_visible(self, index, visible):
        """Show or hide one role row; grid remembers where each part goes."""
        for widget in self.row_widgets[index]:
            if visible:
                widget.grid()
            else:
                widget.grid_remove()

    @staticmethod
    def option_cell(options, number):
        """The options-row cell under tier ``number`` (created on first use)."""
        cells = getattr(options, '_cells', None)
        if cells is None:
            cells = options._cells = {}
        if number not in cells:
            cell = ttk.Frame(options, padding=(3, 0))
            cell.grid(row=0, column=number - 1, sticky='nsew')
            cells[number] = cell
        return cells[number]


class Stack:
    """Rows stacked top to bottom, where exactly one of them takes the slack.

    ``pack`` distributes what is left over, and when there is nothing left over
    it takes it from whatever it packed last. That is how a button bar ended up
    one pixel tall while still answering clicks from nowhere near where it was
    drawn. ``grid`` with a weight on one row and a floor under every other row
    gives the fixed parts their height first, and only then hands the remainder
    to the content.
    """

    def __init__(self, parent):
        self.parent = parent
        self.row = 0
        parent.columnconfigure(0, weight=1)

    def fixed(self, build, *, pad=(0, 5)):
        """One row that keeps the height it asks for, whatever else happens.

        "Asks for" is re-read whenever the widget changes, not frozen at build
        time. Several of these rows are labels driven by a ``StringVar``: they
        are measured empty, then filled with a path or a three-line download
        plan, then cleared again. A height reserved once is wrong twice - and
        when it is wrong high, the row it steals from is the list this screen
        exists to show.
        """
        widget = build(self.parent)
        row, extra = self.row, pad[0] + pad[1]
        widget.grid(row=row, column=0, sticky='ew', pady=pad)

        def remeasure(event=None):
            wanted = widget.winfo_reqheight() + extra
            current = self.parent.grid_rowconfigure(row).get('minsize') or 0
            if abs(int(current) - wanted) > 1:
                self.parent.rowconfigure(row, minsize=wanted)

        self.parent.update_idletasks()
        self.parent.rowconfigure(self.row, weight=0)
        remeasure()
        # Only when the widget itself resizes, so this settles instead of
        # bouncing: the write is skipped once the two agree.
        widget.bind('<Configure>', remeasure, add='+')
        self.row += 1
        return widget

    def grows(self, build, *, pad=(0, 4)):
        """The one row that absorbs and gives up space."""
        widget = build(self.parent)
        widget.grid(row=self.row, column=0, sticky='nsew', pady=pad)
        self.parent.rowconfigure(self.row, weight=1, minsize=80)
        self.row += 1
        return widget

    def host(self):
        """A PanelHost row that takes no space until something is put in it."""
        row = self.row
        self.row += 1
        def show(frame):
            frame.grid(row=row, column=0, sticky='nsew', pady=(12, 0))
            self.parent.rowconfigure(row, weight=1, minsize=120)
        def hide(frame):
            frame.grid_remove()
            self.parent.rowconfigure(row, weight=0, minsize=0)
        return PanelHost(self.parent, show=show, hide=hide)


def _bar(parent, buttons):
    """A row of buttons. ``frame.buttons`` is how a caller reaches them.

    Stack places the row, so a builder can only hand back the frame - and a
    caller that stored the return value as "the button" was then calling
    ``state()`` on a frame, which ttk accepts in silence. The apply button
    simply stopped being disabled when there was nothing to apply.
    """
    frame = ttk.Frame(parent)
    frame.buttons = [_button(frame, text, command, kind=kind, accent=accent)
                     for text, command, kind, accent in buttons]
    return frame


def _label(parent, variable, style='Muted.TLabel'):
    label = ttk.Label(parent, textvariable=variable, style=style,
                      wraplength=780, justify='left')
    return wrap_to_parent(label)


def _note(parent, text):
    label = ttk.Label(parent, text=text, style='Muted.TLabel',
                      wraplength=780, justify='left')
    return wrap_to_parent(label)


def _row(parent, *, side='top'):
    """A bar of controls.

    ``side='bottom'`` reserves the bar's height before the expanding content
    gets any: packed after a tree or a text box that asks to expand, the bar is
    the first thing the layout starves, and at the window's own minimum size
    these buttons shrank to four pixels - still there, still "clickable", but
    nowhere near where they looked.
    """
    frame = ttk.Frame(parent)
    frame.pack(fill='x', pady=(0, 10), side=side)
    return frame


def _button(parent, text, command, kind=None, accent=False):
    style = kind + '.TButton' if kind else ('Accent.TButton' if accent else 'TButton')
    widget = ttk.Button(parent, text=text, command=command, style=style)
    widget.pack(side='left', padx=(0, 8))
    return widget


def _apply_row(parent, w):
    """The apply button, and beside it what applying would download."""
    frame = _bar(parent, (('선택대로 적용', w.apply_selection, None, True),))
    plan = ttk.Label(frame, textvariable=w.choice_plan, style='Muted.TLabel',
                     wraplength=560, justify='left')
    plan.pack(side='left', anchor='w', padx=(4, 0))
    w.choice_plan_label = wrap_to_parent(plan, inset=260, minimum=200)
    return frame


def _progress_row(parent, w):
    """Inline model transfer status; no separate download window."""
    frame = ttk.Frame(parent)
    bar = ttk.Progressbar(frame, mode='determinate', maximum=100)
    bar.pack(side='left', fill='x', expand=True)
    text = ttk.Label(frame, textvariable=w.model_progress_text,
                     style='Muted.TLabel', width=38, anchor='w')
    text.pack(side='left', padx=(10, 0))
    w.model_progress = bar
    w.model_stage_badge = stage_badge(frame)
    return frame


def _summary_row(parent, w):
    """What the catalog says, and where the store is, on one line.

    Left is the count and total; right is the path. They are never both long,
    and the screen below them is a list of twenty-five checkboxes that needs
    every pixel it can get.
    """
    frame = ttk.Frame(parent)
    summary=ttk.Label(frame,textvariable=w.choice_summary,
                      style='Section.TLabel')
    summary.pack(side='left',anchor='w')
    w.choice_summary_label=summary
    storage = ttk.Label(frame, textvariable=w.choice_storage, style='Muted.TLabel',
                        wraplength=520, justify='right')
    storage.pack(side='right', anchor='e', padx=(12, 0))
    # The path re-wraps with the window like every other explanation here, but
    # to what is left beside the summary rather than to the whole row.
    frame.storage = wrap_to_parent(storage, inset=380, minimum=160)
    return frame


def tree_frame(parent, columns, headings, widths, height, *, keep=()):
    """A tree with both-axis navigation and narrow-window column reflow.

    ``keep`` names short columns (numbers) that must not shrink with the rest.
    """
    wrapper=ttk.Frame(parent)
    tree=ttk.Treeview(wrapper,columns=columns,show='headings',height=height)
    for key,title,width in zip(columns,headings,widths):
        tree.heading(key,text=title)
        tree.column(key,width=width,minwidth=60,stretch=True)
    vertical=ttk.Scrollbar(wrapper,orient='vertical',command=tree.yview)
    horizontal=ttk.Scrollbar(wrapper,orient='horizontal',command=tree.xview)
    tree.configure(yscrollcommand=vertical.set,xscrollcommand=horizontal.set)
    vertical.pack(side='right',fill='y')
    horizontal.pack(side='bottom',fill='x')
    tree.pack(side='left',fill='both',expand=True)

    def fit_columns(event):
        # Keep the last column reachable instead of clipping it beyond the
        # right edge of an 880px window. Scrollbars are still available when
        # the OS text scale makes even the minimum column widths too wide.
        available=max(0,event.width-24)
        if available<240:
            return
        natural=sum(widths)
        if natural<=available:
            targets=list(widths)
        else:
            kept=sum(width for key,width in zip(columns,widths) if key in keep)
            ratio=max(0,available-kept)/max(1,natural-kept)
            targets=[width if key in keep else max(60,int(width*ratio))
                     for key,width in zip(columns,widths)]
            excess=sum(targets)-available
            if excess>0:
                for index in sorted(range(len(targets)),key=lambda x:targets[x],reverse=True):
                    take=min(excess,targets[index]-60)
                    targets[index]-=take
                    excess-=take
                    if excess<=0:
                        break
        for key,width in zip(columns,targets):
            if int(tree.column(key,'width'))!=int(width):
                tree.column(key,width=int(width))
    wrapper.bind('<Configure>',fit_columns,add='+')
    wrapper.tree=tree
    return wrapper


#: Context lengths offered for the GPU estimate: label, tokens. Ollama's
#: default is 4K; translation and agents commonly ask for more.
GPU_CONTEXTS = (('2K', 2048), ('4K', 4096), ('8K', 8192), ('16K', 16384),
                ('32K', 32768), ('64K', 65536), ('128K', 131072))


def context_label(tokens):
    """GPU_CONTEXTS label for a token count (nearest offered value)."""
    return min(GPU_CONTEXTS, key=lambda item: abs(item[1] - int(tokens)))[0]


def _gpu_panel(side, w):
    """VRAM in three comparable 100% bars, always independent of install choices."""
    frame=ttk.Frame(side)
    frame.pack(fill='x',pady=(0,7))
    top=ttk.Frame(frame)
    top.pack(fill='x')
    ttk.Label(top,text='GPU 메모리',style='Section.TLabel').pack(side='left')
    ttk.Button(top,text='↻',width=2,command=w.refresh_gpu_advisor).pack(side='right')
    w.gpu_hardware_line=tk.StringVar(master=w.root,value='GPU 확인 전')
    ttk.Label(frame,textvariable=w.gpu_hardware_line,style='Muted.TLabel',
              wraplength=207,justify='left').pack(anchor='w',pady=(2,4))
    w.gpu_selected_model=tk.StringVar(master=w.root,value='모델을 선택하세요')
    ttk.Label(frame,textvariable=w.gpu_selected_model,style='Manage.Card.TLabel',
              wraplength=207,justify='left').pack(anchor='w',pady=(0,4))
    # The KV cache grows with the context, so the estimate is only as good as
    # the context it assumes. Offer the lengths people actually run.
    context_row=ttk.Frame(frame)
    context_row.pack(fill='x',pady=(0,6))
    ttk.Label(context_row,text='컨텍스트',style='Muted.TLabel').pack(side='left')
    w.gpu_context=tk.StringVar(master=w.root,value=context_label(4096))
    combo=ttk.Combobox(context_row,textvariable=w.gpu_context,state='readonly',
                       values=[label for label,_tokens in GPU_CONTEXTS],width=6)
    combo.pack(side='left',padx=(6,0))
    combo.bind('<<ComboboxSelected>>',lambda _event:w.gpu_context_changed(),add='+')
    w.gpu_context_combo=combo

    w.gpu_bars={}
    for key,title in (
        ('used','현재 사용'),('model','선택 모델'),('projected','추가 적재 시'),
    ):
        info=ttk.Frame(frame);info.pack(fill='x')
        ttk.Label(info,text=title,style='Muted.TLabel').pack(side='left')
        number=tk.StringVar(master=w.root,value='확인 전')
        ttk.Label(info,textvariable=number,style='Muted.TLabel').pack(side='right')
        bar=ttk.Progressbar(frame,mode='determinate',maximum=100)
        bar.pack(fill='x',pady=(2,6))
        w.gpu_bars[key]=(bar,number)
    # What the "선택 모델" figure is made of, and where it came from.
    w.gpu_breakdown=tk.StringVar(master=w.root,value='')
    ttk.Label(frame,textvariable=w.gpu_breakdown,style='Muted.TLabel',
              wraplength=207,justify='left').pack(anchor='w',pady=(0,4))

    w.gpu_fit_note=tk.StringVar(master=w.root,
        value='모델의 GPU 적재량은 선택해서 확인합니다.')
    ttk.Label(frame,textvariable=w.gpu_fit_note,style='Muted.TLabel',
              wraplength=182,justify='left').pack(anchor='w')
    ttk.Separator(side).pack(fill='x',pady=(5,7))


def rewrap_labels(container, width):
    """Give every wrapping label under ``container`` the same wrap width.

    The side panel's width is the user's choice now; labels created with a
    fixed wraplength would cut text in a narrow panel and leave a wide one
    half empty.
    """
    stack=[container]
    while stack:
        widget=stack.pop()
        stack.extend(widget.winfo_children())
        if widget.winfo_class()=='TLabel':
            try:current=int(str(widget.cget('wraplength')) or 0)
            except (tk.TclError,ValueError):continue
            if current>0 and abs(current-width)>4:
                widget.configure(wraplength=width)


def _selection_toolbar(parent, w):
    """Simple default choice with optional batch selection tools."""
    frame=ttk.Frame(parent)
    main=ttk.Frame(frame)
    main.pack(fill='x')
    _button(main, '권장 세트', lambda: w.set_selection('recommended'), 'Manage')
    _button(main, '새로고침', w.load_catalog)
    details=ttk.Frame(frame)
    expanded=[False]
    def toggle():
        expanded[0]=not expanded[0]
        if expanded[0]:
            details.pack(fill='x',pady=(3,0))
        else:
            details.pack_forget()
        more.configure(text='전체 선택 · 해제 ▾' if expanded[0] else '전체 선택 · 해제 ▸')
    more=ttk.Button(main,text='전체 선택 · 해제 ▸',
                    style='Manage.Details.TButton',command=toggle)
    more.pack(side='right')
    w.model_side_toggle_text=tk.StringVar(master=w.root,value='GPU 패널 숨기기 ▸')
    ttk.Button(main,textvariable=w.model_side_toggle_text,
               style='Manage.Details.TButton',
               command=w.toggle_model_side).pack(side='right',padx=(0,8))
    _button(details,'전체 선택',lambda:w.set_selection('all'))
    _button(details,'전체 해제',lambda:w.set_selection('none'))
    return frame


#: Catalogue views: key, label. Keys are what ``catalog_view_key`` returns.
CATALOG_VIEWS = (
    ('all', '전체 보기'),
    ('installed', '설치된 모델만'),
    ('changes', '바뀔 모델만'),
)


def _filter_row(parent, w):
    """Name search and view choice for the catalogue, with the legend beside.

    Typing narrows the table to matching cards (tag, description, note or
    role); the view narrows it to installed models or to the ones applying
    would change. Esc in the box clears the search.
    """
    frame = ttk.Frame(parent)
    w.catalog_filter_text = tk.StringVar(master=w.root, value='')
    w.catalog_filter_view = tk.StringVar(master=w.root, value=CATALOG_VIEWS[0][1])
    w.catalog_filter_count = tk.StringVar(master=w.root, value='')
    ttk.Label(frame, text='찾기', style='Muted.TLabel').pack(side='left')
    entry = ttk.Entry(frame, textvariable=w.catalog_filter_text, width=18)
    entry.pack(side='left', padx=(6, 6))
    entry.bind('<Escape>', lambda _event: w.catalog_filter_text.set(''))
    view = ttk.Combobox(frame, textvariable=w.catalog_filter_view, state='readonly',
                        values=[label for _key, label in CATALOG_VIEWS], width=12)
    view.pack(side='left')
    view.bind('<<ComboboxSelected>>', lambda _event: w.apply_catalog_filter(), add='+')
    w.catalog_filter_text.trace_add('write', lambda *_: w.schedule_catalog_filter())
    ttk.Label(frame, textvariable=w.catalog_filter_count,
              style='Muted.TLabel').pack(side='left', padx=(8, 0))
    w.catalog_filter_entry, w.catalog_filter_combo = entry, view
    legend = ttk.Label(frame, text='체크 = 설치 또는 유지 · GPU 버튼은 모델 실행 예상량만 확인합니다.',
                       style='Muted.TLabel')
    legend.pack(side='right', anchor='e', padx=(12, 0))

    def fit_legend(event):
        # The legend only repeats what each card's checkbox says. Where it
        # would wrap, it would take list rows on a small window, so it steps
        # aside instead (two fixed states, judged from the text's own width).
        controls = sum(child.winfo_reqwidth() + 8 for child in frame.pack_slaves()
                       if child is not legend)
        fits = event.width - controls >= legend.winfo_reqwidth() + 12
        if fits and not legend.winfo_manager():
            legend.pack(side='right', anchor='e', padx=(12, 0))
        elif not fits and legend.winfo_manager():
            legend.pack_forget()
    frame.bind('<Configure>', fit_legend, add='+')
    frame.legend = legend
    return frame


def catalog_view_key(label):
    """The CATALOG_VIEWS key for a combobox label (unknown labels mean 'all')."""
    return next((key for key, text in CATALOG_VIEWS if text == label), 'all')


def _disk_toolbar(parent, w):
    """Advanced disk repair actions should never overflow the header."""
    frame=ttk.Frame(parent)
    _bar(frame, (
        ('인덱스 갱신',w.refresh_models,'Manage',False),
        ('모델 고르기',lambda:w.model_tabs.select(w.model_pages['choose']),None,False))).pack(fill='x')
    disclosure=Disclosure(frame,'저장소 · 공용 설정')
    _bar(disclosure.body, (
        ('모델 저장소 권한 보호',w.repair_sharing,'Manage',False),
        ('일반 Ollama 경로 연결',w.connect_external_ollama,'Manage',False))).pack(fill='x')
    return frame


#: Width the role table needs before the GPU panel may take room beside it:
#: the role column plus three tier cards that still fit a checkbox and badge.
TIER_MIN_WIDTH = 215
#: The table's scrollbar, its inner padding and the drag handle.
CATALOG_CHROME = 46
CATALOG_MIN_WIDTH = CatalogMatrix.ROLE_WIDTH + 3 * TIER_MIN_WIDTH + CATALOG_CHROME
#: Narrowest the user may squeeze tier cards by dragging the panel wider.
CATALOG_DRAG_MIN_WIDTH = CatalogMatrix.ROLE_WIDTH + 3 * 160 + CATALOG_CHROME


def _scroll_frame(parent, w):
    """Catalog on the left, always-visible compact uncatalogued models at right."""
    outer = ttk.Frame(parent)
    outer.columnconfigure(0, weight=1)
    outer.columnconfigure(1, weight=0)
    outer.columnconfigure(2, weight=0)
    outer.rowconfigure(0, weight=1)
    scroller = ScrollArea(outer, place=False)
    outer.scroller = scroller
    scroller.frame.grid(row=0, column=0, sticky='nsew')
    w.page_scrolls['models.choose'] = scroller
    w.choice_body = scroller.body

    w.model_side_width = SIDE_DEFAULT_WIDTH
    w.model_side_user_sized = False
    side = ttk.Frame(outer, padding=(4, 2), width=w.model_side_width)
    w.model_side = side
    side.grid(row=0, column=2, sticky='nsew')
    # The panel's content is packed, so it is pack propagation that has to be
    # stopped for ``width`` to hold. With only grid propagation off, the panel
    # asked for the width of its (1px) canvas and the GPU bars and the extra
    # installed models were squeezed to an empty scrollbar.
    side.grid_propagate(False)
    side.pack_propagate(False)
    # A handle between the table and the panel: drag it to give either side
    # more room. The width is remembered for the next start.
    handle = ttk.Frame(outer, width=SIDE_HANDLE_WIDTH, cursor='sb_h_double_arrow',
                       style='Sidebar.TFrame')
    handle.grid(row=0, column=1, sticky='ns', padx=(2, 0))
    # A visible grip, so the handle reads as something to drag.
    grip = ttk.Label(handle, text='⋮', style='Sidebar.TLabel', cursor='sb_h_double_arrow')
    grip.place(relx=0.5, rely=0.5, anchor='center')
    w.model_side_handle = handle
    drag = {}

    def press(event):
        # Start from what is shown, which a saved width may exceed.
        drag.update(x=event.x_root, width=side.winfo_width())

    def motion(event):
        if 'x' not in drag:
            return
        w.set_model_side_width(drag['width'] - (event.x_root - drag['x']))

    def release(_event):
        if drag.pop('x', None) is not None:
            w.save_models_view_preferences()
    for widget in (handle, grip):
        widget.bind('<ButtonPress-1>', press)
        widget.bind('<B1-Motion>', motion)
        widget.bind('<ButtonRelease-1>', release)
    # The GPU inspector is independently scrollable on very short/high-DPI
    # windows. Its third bar and the extra-model button are never cut off.
    gpu_scroll=ScrollArea(side)
    w.page_scrolls['models.gpu']=gpu_scroll
    side_body=gpu_scroll.body
    _gpu_panel(side_body, w)

    w.uncatalogued_expanded=False
    w.uncatalogued_panel = ScrollArea(side_body)
    w.uncatalogued_body = w.uncatalogued_panel.body
    w.uncatalogued_managed_body = ttk.Frame(w.uncatalogued_body)
    w.uncatalogued_managed_body.pack(fill='x')
    w.uncatalogued_external_body = ttk.Frame(w.uncatalogued_body)
    w.uncatalogued_external_body.pack(fill='x')
    w.uncatalogued_panel.frame.configure(height=160)
    w.uncatalogued_panel.frame.pack_forget()
    def toggle_more():
        w.uncatalogued_expanded=not w.uncatalogued_expanded
        if w.uncatalogued_expanded:
            w.uncatalogued_panel.frame.pack(fill='both',expand=True)
            w.uncatalogued_panel.bind_content()
        else:
            w.uncatalogued_panel.frame.pack_forget()
        more.configure(text='기타 설치 모델 ▾' if w.uncatalogued_expanded
                       else '기타 설치 모델 ▸')
    more=ttk.Button(side_body,text='기타 설치 모델 ▸',
                    style='Manage.Details.TButton',command=toggle_more)
    more.pack(fill='x',anchor='w')
    gpu_scroll.bind_content()
    # The panel shows by itself only while the table keeps room for its
    # cards; narrower, it steps aside until the user asks for it (the toggle,
    # or a card's GPU button). ``model_side_pref`` is None while automatic.
    w.model_side_pref = None
    wrapped = [None]

    def rewrap(force=False):
        width = max(140, int(side.cget('width')) - SIDE_TEXT_INSET)
        if force or wrapped[0] != width:
            wrapped[0] = width
            rewrap_labels(side, width)
    # Rows added later (extra installed models) wrap to the panel too.
    w.rewrap_model_side = lambda: rewrap(force=True)

    def place_side(width=None):
        width = outer.winfo_width() if width is None else int(width)
        wanted = side_width_for(w.model_side_width, width,
                                user_sized=w.model_side_user_sized)
        if int(side.cget('width')) != wanted:
            side.configure(width=wanted)
        rewrap()
        # Shown by itself whenever the narrowest panel still leaves the table
        # its room; a width the user dragged to is then honoured as it is.
        roomy = width - SIDE_MIN_WIDTH >= CATALOG_MIN_WIDTH
        show = roomy if w.model_side_pref is None else w.model_side_pref
        if show and not side.winfo_manager():
            side.grid()
            handle.grid()
        elif not show and side.winfo_manager():
            side.grid_remove()
            handle.grid_remove()
        if hasattr(w, 'model_side_toggle_text'):
            w.model_side_toggle_text.set('GPU 패널 숨기기 ▸' if show else '◂ GPU 패널 보기')
    w.place_model_side = place_side
    w.model_side_outer = outer
    outer.bind('<Configure>', lambda event: place_side(event.width), add='+')
    return outer


#: GPU · extra-models panel width: default, the narrowest that still reads,
#: and the widest it may take of the model screen (a share, never all of it).
SIDE_DEFAULT_WIDTH = 320
SIDE_MIN_WIDTH = 220
SIDE_MAX_SHARE = 0.5
SIDE_HANDLE_WIDTH = 8
#: Scrollbars and padding between the panel's edge and its wrapped text.
SIDE_TEXT_INSET = 40


def side_width_for(preferred, outer_width, *, user_sized=False):
    """The panel width to use, between SIDE_MIN_WIDTH and half the screen.

    The default width also gives way to the table: it shrinks (to no less
    than the minimum) rather than squeeze the tier cards below their width.
    A width the user dragged to is kept unless the cards would become too
    narrow to read (CATALOG_DRAG_MIN_WIDTH).
    """
    outer_width = int(outer_width)
    if outer_width <= 1:                       # not laid out yet
        return int(max(SIDE_MIN_WIDTH, int(preferred)))
    table = CATALOG_DRAG_MIN_WIDTH if user_sized else CATALOG_MIN_WIDTH
    widest = min(int(outer_width * SIDE_MAX_SHARE), outer_width - table)
    widest = max(SIDE_MIN_WIDTH, widest)
    return int(max(SIDE_MIN_WIDTH, min(int(preferred), widest)))


def build(parent, w):
    w.model_tabs = ttk.Notebook(parent)
    w.model_tabs.pack(fill='both', expand=True)
    pages = (('stack', '현재 스택', _stack),
             ('choose', '설치 · 모델 관리', _choose),
             ('disk', '디스크 사용량', _disk),
             ('speech', '음성 인식 (자막)', speech_models_view.build))
    w.model_pages = {}
    for key, title, builder in pages:
        page = ttk.Frame(w.model_tabs, padding=(5, 7))
        w.model_tabs.add(page, text=title)
        w.model_pages[key] = page
        builder(page, w)
    # Most users open Models to browse or manage installations. The runtime
    # stack remains one click away, and the Ollama repair action selects it.
    w.model_tabs.select(w.model_pages['choose'])
    # 음성 인식 탭은 열 때마다 엔진·모델 상태를 다시 확인한다(파일 확인만, 네트워크 없음).
    def tab_changed(_event):
        if w.model_tabs.select() == str(w.model_pages['speech']):
            w.refresh_speech_status()
    w.model_tabs.bind('<<NotebookTabChanged>>', tab_changed, add='+')


def _stack(parent, w):
    layout = Stack(parent)
    layout.fixed(lambda box: _bar(box, (
        ('상태 새로고침', w.refresh_stack, 'Manage', False),
        ('Ollama 시작 / 확인', w.ensure_ollama, None, False),
        ('받으러 가기', lambda: w.model_tabs.select(w.model_pages['choose']), None, False))))
    w.stack_summary = tk.StringVar(master=w.root,
                                   value='메모리와 설치 상태를 아직 확인하지 않았습니다.')
    layout.fixed(lambda box: _label(box, w.stack_summary))
    w.stack_tree = layout.grows(lambda box: tree_frame(
        box, ('role', 'model', 'need', 'disk'),
        ('역할', '지금 선택될 모델', '필요 메모리', '디스크'), (170, 430, 110, 90), 6)).tree
    w.stack_tree.bind('<<TreeviewSelect>>', lambda event: w.show_stack_detail())
    w.stack_detail = layout.fixed(lambda box: text_box(box, height=5, place=False))
    set_text(w.stack_detail, '역할을 선택하면 그 역할의 전체 사다리와 각 단계의 설치 여부를 보여 줍니다.')
    w.hosts['models'] = layout.host()
    layout.fixed(lambda box: _note(box,
        '선택 모델은 지금 여유 메모리를 기준으로 기존 실행 사다리가 정합니다. '
        '"모델 고르기"에서 받아 두면 그 단계가 실제로 쓰입니다.'))


def _choose(parent, w):
    layout = Stack(parent)
    layout.fixed(lambda box: _selection_toolbar(box,w),pad=(0,3))
    # Finding one model among thirty cards meant scrolling the whole table.
    # The filter shares the row with the legend it used to sit under.
    layout.fixed(lambda box: _filter_row(box, w), pad=(0, 3))
    # Two lines that each said one short thing, stacked above the list. On a
    # laptop that list had ninety-nine pixels to show twenty-five models in,
    # so the header shares one row and gives the rest back.
    w.choice_summary = tk.StringVar(master=w.root, value='카탈로그를 아직 읽지 않았습니다.')
    w.choice_storage = tk.StringVar(master=w.root, value='')
    header = layout.fixed(lambda box: _summary_row(box, w), pad=(0, 6))
    w.choice_storage_label = header.storage
    w.choice_scroller = layout.grows(lambda box: _scroll_frame(box, w)).scroller
    w.choice_vars = {}
    ttk.Label(w.choice_body, text='카탈로그를 읽는 중...', style='Muted.TLabel').pack(anchor='w')
    # The action this whole screen exists for. It is a fixed row, so it cannot
    # be the thing the layout gives up when the window is small - and the plan
    # it is about to carry out rides beside it rather than on a row of its own,
    # because that row was three lines tall and the list under it was one.
    w.choice_plan = tk.StringVar(master=w.root, value='')
    w.apply_button = layout.fixed(lambda box: _apply_row(box, w)).buttons[0]
    w.model_progress_text = tk.StringVar(master=w.root, value='대기')
    layout.fixed(lambda box: _progress_row(box, w), pad=(0, 6))



def _disk(parent, w):
    layout = Stack(parent)
    layout.fixed(lambda box:_disk_toolbar(box,w),pad=(0,4))
    w.model_summary = tk.StringVar(master=w.root, value=str(w.services.model_dir))
    layout.fixed(lambda box: _label(box, w.model_summary), pad=(0, 4))
    # Whether every Windows account can really use this store is a fact about
    # the machine, not about the path, so it gets its own line and can say it
    # does not know.
    w.sharing_summary = tk.StringVar(master=w.root, value='공용 상태 확인 중...')
    layout.fixed(lambda box: _label(box, w.sharing_summary), pad=(0, 8))
    w.external_store_summary = tk.StringVar(master=w.root, value='일반 Ollama 경로 상태 미확인')
    layout.fixed(lambda box: _label(box, w.external_store_summary), pad=(0, 7))
    w.model_tree = layout.grows(lambda box: tree_frame(
        box, ('name', 'size', 'shared', 'exclusive', 'status'),
        ('Model', 'Size (GiB)', 'Shared', 'Exclusive', 'Files'),
        (330, 100, 100, 100, 140), 7)).tree
    w.model_tree.bind('<<TreeviewSelect>>', lambda event: w.show_model_details())
    w.model_details = layout.fixed(lambda box: text_box(box, height=6, place=False))
    set_text(w.model_details, '모델을 선택하면 manifest와 blob 구성을 보여 줍니다.\n'
                              '참조 없는 파일은 관찰 결과일 뿐, 삭제 허가가 아닙니다.')
    layout.fixed(lambda box: _note(box,
        '모든 모델은 이 한 곳에 모입니다. 파일을 직접 지우지 마세요 — '
        '여러 모델이 같은 계층을 공유합니다.'))
