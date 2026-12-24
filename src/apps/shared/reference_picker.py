"""번역·자막 화면이 함께 쓰는 '이전 회차 번역본' 고르기.

이미 번역한 앞 회차를 고르면 번역이 그 줄거리·말투·이름 표기를 이어받는다. 원본 옆에서 앞 회차로 보이는
번역본을 찾으면 알려 주기만 하고, 쓸지는 사용자가 정한다. 회차마다 다른 선택이라 저장하지 않는다.
"""
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from .widgets import wrap_to_parent

HELP = ('이미 번역한 앞 회차를 고르면 줄거리·말투·이름 표기를 이어받아 번역합니다. '
        '원문이 옆에 있으면 이름 표기를 더 정확히 맞춥니다.')


def names_text(paths):
    names = [Path(path).name for path in paths]
    return ', '.join(names[:3]) + (' 외 %d개' % (len(names) - 3) if len(names) > 3 else '')


class ReferencePicker:
    """paths: 고른 번역본(파일·폴더) 경로들. 번역을 시작할 때 화면이 읽는다."""

    def __init__(self, parent, w, *, key, pattern, target, friendly, on_change):
        self.w, self.key, self.pattern, self.target = w, key, pattern, target
        self._friendly, self._on_change = friendly, on_change
        self.paths, self.found, self.source = (), (), ''
        self.text = tk.StringVar(master=w.root)
        row = ttk.Frame(parent)
        row.pack(fill='x', pady=(10, 0))
        ttk.Label(row, text='이전 회차 번역본 (선택)').pack(side='left')
        ttk.Button(row, text='지우기', command=self.clear).pack(side='right', padx=(5, 0))
        ttk.Button(row, text='폴더…', command=self.choose_folder).pack(side='right', padx=(5, 0))
        ttk.Button(row, text='파일…', command=self.choose_files).pack(side='right', padx=(5, 0))
        ttk.Entry(row, textvariable=self.text, state='readonly').pack(side='left', fill='x', expand=True, padx=(6, 0))
        line = ttk.Frame(parent)
        line.pack(fill='x', pady=(4, 0))
        self.accept = ttk.Button(line, text='참고하기', command=lambda: self.use(self.found))
        self.note = ttk.Label(line, text=HELP, style='Muted.TLabel', justify='left', wraplength=600)
        self.note.pack(side='left', fill='x', expand=True)
        wrap_to_parent(self.note, inset=110)
        target.trace_add('write', lambda *_: self._target_changed())

    def _show(self, text):
        self.note.configure(text=text)
        offer = bool(self.found and not self.paths)
        if offer and not self.accept.winfo_manager():
            self.accept.pack(side='right', padx=(8, 0), before=self.note)
        elif not offer:
            self.accept.pack_forget()

    def _start_dir(self):
        folder = Path(self.source).parent if self.source else None
        return str(folder) if folder and folder.is_dir() else ''

    def choose_files(self):
        self.use(filedialog.askopenfilenames(
            parent=self.w.root, title='이미 번역한 이전 회차(여러 개 선택 가능)', initialdir=self._start_dir(),
            filetypes=[('번역본', self.pattern), ('모든 파일', '*.*')]))

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.w.root, title='이미 번역한 이전 회차 폴더', mustexist=True,
                                         initialdir=self._start_dir())
        self.use((folder,) if folder else ())

    def use(self, paths):
        """번역본을 정하고, 번역을 시작하기 전에 읽을 수 있는지 확인해 알려 준다."""
        if not paths:
            return
        self.paths = tuple(str(path) for path in paths)
        self.text.set(names_text(self.paths))
        self._on_change()
        self._check()

    def clear(self):
        self.paths = ()
        self.text.set('')
        self._on_change()
        self._offer()

    def _offer(self):
        self._show('이전 회차로 보이는 번역본: ' + names_text(self.found) if self.found else HELP)

    def _check(self):
        if not self.paths:
            return
        chosen, target, source = self.paths, self.target.get(), self.source
        self._show('번역본을 읽는 중...')

        def current():
            return self.paths == chosen and self.target.get() == target

        def done(found):
            episodes, paired = found
            if not current():
                self._check()           # 읽는 사이에 고른 것이 바뀌었다
            else:
                self._show('→ %d개 회차의 줄거리·말투·이름 표기를 이어받습니다. %s' % (episodes, (
                    '원문도 찾음(%d개): 이름을 지난 표기 그대로 맞춥니다.' % paired if paired else
                    '원문을 찾지 못해 번역문만 참고합니다.')))

        def failed(exc):
            if not current():
                self._check()
            else:
                self._show('참고할 수 없습니다: ' + self._friendly(exc))
        self.w.run_task(self.key + '.check', lambda: self.w.services.translator.inspect_reference(chosen, target, source),
                        done, mutate=False, announce=False, error=failed)

    def _target_changed(self):
        self.suggest(self.source)
        if self.paths:
            self._check()

    def suggest(self, source):
        """번역할 원본을 골랐다: 앞 회차로 보이는 번역본을 찾아 알려 준다.
        다른 원본으로 바꾸면 고른 번역본을 비운다(앞 작품의 이름 표기가 모르는 사이에 섞이지 않게)."""
        source = str(source or '')
        if self.source and source != self.source and self.paths:
            self.paths = ()
            self.text.set('')
            self._on_change()
        self.source, self.found = source, ()
        if not self.paths:
            self._offer()
        if not self.source:
            return
        wanted, target = self.source, self.target.get()

        def done(found):
            if self.source != wanted or self.target.get() != target:
                self.suggest(self.source)           # 찾는 사이에 원본이나 언어가 바뀌었다
                return
            self.found = tuple(found)
            if not self.paths:
                self._offer()
        self.w.run_task(self.key + '.find', lambda: self.w.services.translator.previous_episodes(wanted, target),
                        done, mutate=False, announce=False, error=lambda _exc: None)
