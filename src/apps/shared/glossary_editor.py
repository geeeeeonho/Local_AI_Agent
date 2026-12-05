"""번역 결과의 용어 사전을 보고 고치는 표(번역 도구·자막 도구가 함께 쓴다).

번역이 끝나면 모델이 정한 용어(원문 → 번역)를 보여 준다. 항목을 골라 번역을 고치거나 새 항목을
더한 뒤 [바꾼 용어 적용]을 누르면, 화면이 넘긴 on_apply(바뀐 것들 {원문: 새 번역})가 그 용어가 든
구간만 다시 번역한다. 고친 항목은 굵게 표시하고 [되돌리기]로 원래 값으로 돌릴 수 있다.

on_review를 넘기면 [AI 검토]가 생긴다. 화면이 추론 모델로 용어를 검토해 show_advice(제안들)로
돌려주면 표의 'AI 제안' 칸에 보이고, 받아들인 제안은 고친 용어와 똑같이 [바꾼 용어 적용]으로 반영한다.

용어가 많으면 화면 안 탭이 좁으므로 [큰 창으로 보기]로 같은 내용을 크기 조절되는 창에서 다룰 수 있다.
두 화면은 같은 상태(원래 값·현재 값·제안·입력 칸)를 함께 쓰므로 어느 쪽에서 고쳐도 둘 다 바뀐다.
"""
import tkinter as tk
from tkinter import ttk

from .themes import themed
from .widgets import wrap_to_parent

INLINE_ROWS = 9         # 탭 안 표 높이(줄). 테마 줄 높이가 커서 이 이상이면 다른 탭까지 길어진다
WINDOW_SIZE = '960x680'


class _TermsView:
    """용어 표 하나(탭 안 또는 큰 창). 상태는 GlossaryEditor가 갖고, 이 객체는 위젯만 갖는다."""

    def __init__(self, editor, parent, *, rows, remember_label, window=False):
        self.editor = editor
        self.frame = ttk.Frame(parent, padding=10 if window else 0)
        self.frame.pack(fill='both', expand=True)
        self.note = ttk.Label(self.frame, text=editor.note_text, style='Muted.TLabel', justify='left',
                              wraplength=600)
        self.note.pack(anchor='w', fill='x', pady=(0, 6)); wrap_to_parent(self.note, inset=40)

        tools = ttk.Frame(self.frame); tools.pack(fill='x', pady=(0, 6))
        ttk.Label(tools, text='찾기').pack(side='left')
        ttk.Entry(tools, textvariable=editor.query, width=18).pack(side='left', padx=(4, 8))
        self.count = ttk.Label(tools, text='', style='Muted.TLabel')
        self.count.pack(side='left')
        if not window:
            ttk.Button(tools, text='큰 창으로 보기 ⤢', command=editor.open_window).pack(side='right')
        self.review_button = None
        if editor.on_review is not None:
            self.review_button = ttk.Button(tools, text='AI 검토 (고급 추론)', command=editor.review,
                                            state='disabled')
            self.review_button.pack(side='right', padx=(0, 6))

        # 아래 입력·단추 줄을 표보다 먼저 배치한다. 창이 표가 원하는 높이보다 작아도 줄어드는 쪽은
        # 표이고, 입력 칸과 [바꾼 용어 적용]은 잘리지 않는다.
        bottom = ttk.Frame(self.frame); bottom.pack(side='bottom', fill='x')
        # 표 + 세로 스크롤 막대. 큰 창에서는 남는 높이를 모두 표가 쓴다.
        holder = ttk.Frame(self.frame); holder.pack(fill='both', expand=True)
        self.table = ttk.Treeview(holder, columns=('source', 'target', 'advice'), show='headings',
                                  height=rows, selectmode='browse')
        for column, text, width in (('source', '원문', 200), ('target', '번역', 220), ('advice', 'AI 제안', 200)):
            self.table.heading(column, text=text)
            self.table.column(column, width=width, minwidth=80, stretch=True)
        self.table.tag_configure('changed', font=('Segoe UI', 9, 'bold'))
        bar = ttk.Scrollbar(holder, orient='vertical', command=self.table.yview)
        self.table.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.table.pack(side='left', fill='both', expand=True)
        self.table.bind('<<TreeviewSelect>>', lambda _e: editor.selected(self))
        self.table.bind('<Double-1>', lambda _e: self.target_entry.focus_set())
        self.table.bind('<Delete>', lambda _e: editor.revert())

        # AI 제안이 있을 때만 보이는 줄: 고른 항목의 이유와 받아들이기 단추.
        self.advice_row = ttk.Frame(bottom)
        self.reason = ttk.Label(self.advice_row, text='', justify='left', wraplength=600)
        self.reason.pack(side='left', fill='x', expand=True); wrap_to_parent(self.reason, inset=260)
        ttk.Button(self.advice_row, text='제안 모두 받기', command=editor.accept_all).pack(side='right')
        ttk.Button(self.advice_row, text='이 제안 받기', command=editor.accept).pack(side='right', padx=(0, 4))

        self.edit = ttk.Frame(bottom); self.edit.pack(fill='x', pady=(6, 0))
        ttk.Label(self.edit, text='원문').pack(side='left')
        ttk.Entry(self.edit, textvariable=editor.source, width=18).pack(side='left', padx=(4, 8))
        ttk.Label(self.edit, text='번역').pack(side='left')
        self.target_entry = ttk.Entry(self.edit, textvariable=editor.target)
        self.target_entry.pack(side='left', fill='x', expand=True, padx=(4, 6))
        self.target_entry.bind('<Return>', lambda _e: editor.set_term())
        ttk.Button(self.edit, text='고치기 / 추가', command=editor.set_term).pack(side='left')
        ttk.Button(self.edit, text='되돌리기', command=editor.revert).pack(side='left', padx=(4, 0))

        actions = ttk.Frame(bottom); actions.pack(fill='x', pady=(6, 0))
        ttk.Checkbutton(actions, text=remember_label, variable=editor.remember).pack(side='left')
        self.apply_button = ttk.Button(actions, text='바꾼 용어 적용', style='Accent.TButton',
                                       command=editor.apply, state='disabled')
        self.apply_button.pack(side='right')

    def render(self, rows, select, changed, advice, palette):
        self.note.configure(text=self.editor.note_text)
        if palette is not None:
            self.table.tag_configure('advice', foreground=palette.warning)
        self.table.delete(*self.table.get_children())
        for source, target in rows:
            tags = (('changed',) if source in changed else ()) + (('advice',) if source in advice else ())
            item = advice.get(source)
            iid = self.table.insert('', 'end', values=(source, target, item.suggestion if item else ''),
                                    tags=tags)
            if source == select:
                self.table.selection_set(iid)
                self.table.see(iid)
        total, shown = len(self.editor.current), len(rows)
        parts = ['용어 %d개' % total if shown == total else '%d / %d개 표시' % (shown, total)]
        if changed:
            parts.append('고친 것 %d' % len(changed))
        if advice:
            parts.append('AI 제안 %d' % len(advice))
        self.count.configure(text=' · '.join(parts))
        if advice and not self.advice_row.winfo_manager():
            self.advice_row.pack(fill='x', pady=(6, 0), before=self.edit)
        elif not advice and self.advice_row.winfo_manager():
            self.advice_row.pack_forget()
        self.show_reason()

    def show_reason(self):
        item = self.editor.advice.get(self.editor.source.get().strip())
        self.reason.configure(text=('AI 제안: %s → %s%s' % (item.current, item.suggestion,
                                                         (' · ' + item.reason) if item.reason else ''))
                              if item else '표에서 AI 제안이 있는 항목(색 글자)을 고르면 이유가 보입니다.')

    def busy(self, apply_ready, review_ready):
        self.apply_button.configure(state='normal' if apply_ready else 'disabled')
        if self.review_button is not None:
            self.review_button.configure(state='normal' if review_ready else 'disabled')


class GlossaryEditor:
    def __init__(self, parent, root, *, on_apply, on_review=None,
                 remember_label='고정 용어집에도 추가(다음 번역에도 적용)'):
        self.root = root
        self.on_apply = on_apply
        self.on_review = on_review
        self.remember_label = remember_label
        self.original = {}
        self.current = {}
        self.advice = {}            # {원문: TermAdvice}
        self.note_text = '번역을 마치면 원문 용어와 번역이 여기에 표시됩니다.'
        self._busy = False
        self.source = tk.StringVar(master=root)
        self.target = tk.StringVar(master=root)
        self.query = tk.StringVar(master=root)
        self.remember = tk.BooleanVar(master=root, value=True)
        self.query.trace_add('write', lambda *_: self._render(select=self.source.get().strip()))
        self.window = None
        self.views = [_TermsView(self, parent, rows=INLINE_ROWS, remember_label=remember_label)]
        self.frame = self.views[0].frame
        self._render()

    # 예전 코드·시험이 쓰던 이름: 탭 안 화면의 위젯
    @property
    def table(self):
        return self.views[0].table

    @property
    def apply_button(self):
        return self.views[0].apply_button

    @property
    def review_button(self):
        return self.views[0].review_button

    @property
    def note(self):
        return self.views[0].note

    def load(self, terms, *, note=''):
        """새 결과의 용어 사전으로 바꾼다(고치던 내용과 AI 제안은 버린다)."""
        self.original = dict(terms)
        self.current = dict(terms)
        self.advice = {}
        self._busy = False
        self.note_text = note or ('용어 %d개. 항목을 골라 번역을 고치거나 새 항목을 더한 뒤 [바꾼 용어 적용]을 '
                                  '누르면 그 용어가 든 줄만 다시 번역합니다.' % len(terms)
                                  + (' [AI 검토]는 추론 모델이 문맥·일관성을 따져 고칠 용어를 제안합니다.'
                                     if self.on_review is not None else ''))
        self._render()

    def changes(self):
        return {source: target for source, target in self.current.items()
                if target and self.original.get(source) != target}

    def set_term(self):
        source, target = self.source.get().strip(), self.target.get().strip()
        if source and target:
            self.current[source] = target
            self._render(select=source)

    def revert(self):
        source = self.source.get().strip()
        if source in self.original:
            self.current[source] = self.original[source]
        else:
            self.current.pop(source, None)
        self._render(select=source if source in self.current else None)

    # ── AI 검토 ──
    def review(self):
        if self.on_review is not None and self.current and not self._busy:
            self.on_review(dict(self.current))

    def show_advice(self, advice, *, note=''):
        """검토 결과(TermAdvice들)를 표에 보인다. 지금 값과 같아진 제안은 뺀다."""
        self._busy = False
        self.advice = {item.source: item for item in advice
                       if item.source in self.current and item.suggestion != self.current[item.source]}
        self.note_text = note or (('AI 제안 %d개. 항목을 골라 이유를 보고 [이 제안 받기] 또는 [제안 모두 받기] 후 '
                                   '[바꾼 용어 적용]을 누르세요.' % len(self.advice)) if self.advice else
                                  'AI 검토 결과 고칠 용어가 없습니다.')
        first = next(iter(self.advice), None)
        if first:
            self.source.set(first)
            self.target.set(self.current.get(first, ''))
        self._render(select=first)

    def accept(self):
        item = self.advice.pop(self.source.get().strip(), None)
        if item is not None:
            self.current[item.source] = item.suggestion
            self.target.set(item.suggestion)
            self._render(select=item.source)

    def accept_all(self):
        for item in self.advice.values():
            self.current[item.source] = item.suggestion
        self.advice = {}
        self._render(select=self.source.get().strip())

    # ── 상태 ──
    def busy(self, value):
        self._busy = bool(value)
        for view in self.views:
            view.busy(not value and bool(self.changes()),
                      not value and bool(self.current) and self.on_review is not None)

    def selected(self, view):
        selected = view.table.selection()
        if selected:
            source = view.table.item(selected[0], 'values')[0]
            self.source.set(source)
            self.target.set(self.current.get(source, ''))
            for each in self.views:
                each.show_reason()

    def open_window(self):
        """같은 용어 사전을 크기를 바꿀 수 있는 큰 창에서 연다(이미 열려 있으면 앞으로)."""
        if self.window is not None and self.window.winfo_exists():
            self.window.deiconify(); self.window.lift(); self.window.focus_set()
            return
        window = self.window = themed(tk.Toplevel(self.root), background='bg')
        window.title('용어 사전 검토')
        window.geometry(WINDOW_SIZE)
        window.minsize(560, 420)
        view = _TermsView(self, window, rows=12, remember_label=self.remember_label, window=True)
        self.views.append(view)
        controller = getattr(self.root, '_localai_theme', None)
        if controller is not None:
            controller.refresh(window)

        def close():
            if view in self.views:
                self.views.remove(view)
            self.window = None
            window.destroy()
        window.protocol('WM_DELETE_WINDOW', close)
        window.bind('<Escape>', lambda _e: close())
        self._render(select=self.source.get().strip())

    def _rows(self):
        query = self.query.get().strip().lower()
        changed = self.changes()
        rows = [(source, target) for source, target in self.current.items()
                if not query or query in source.lower() or query in target.lower()
                or (source in self.advice and query in self.advice[source].suggestion.lower())]
        # 위에서부터: AI 제안 → 고친 것 → 나머지(가나다순)
        rows.sort(key=lambda pair: (pair[0] not in self.advice, pair[0] not in changed, pair[0].lower()))
        return rows, changed

    def _render(self, select=None):
        rows, changed = self._rows()
        controller = getattr(self.root, '_localai_theme', None)
        palette = getattr(controller, 'palette', None)
        for view in self.views:
            view.render(rows, select, changed, self.advice, palette)
        self.busy(self._busy)

    def apply(self):
        changes = self.changes()
        if changes:
            self.on_apply(changes, self.remember.get())

    _apply = apply      # 예전 이름
