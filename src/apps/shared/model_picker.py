"""도구 화면의 모델 선택 칸 아래에 붙는 분류표와 예상 GPU 사용량.

모델 선택 칸에는 이름만 나와서, 그 모델이 어느 등급·용도인지와 이 PC의 GPU에 올라가는지는 Models 화면에
가야 알 수 있었다. 설치된 모델을 Models 화면과 같은 분류로 나열하고, 줄을 누르면 그 모델이 선택된다.
"""
import tkinter as tk
from tkinter import ttk

from services.models.advisor import estimate_for, is_loaded, load_state, projection
from services.tools.translation import typical_context
from .models_view import tree_frame, model_display_name
from .widgets import wrap_to_parent

COLUMNS = (('level', '단계', 50), ('model', '모델', 270), ('roles', '분류', 260),
           ('note', '특징', 130), ('gpu', '예상 GPU', 135), ('state', '상태', 200))
#: load_state -> 표에 쓰는 짧은 글, 요약에 쓰는 설명
STATES = {'loaded': ('적재됨', '지금 GPU에 적재됨'), 'fits': ('여유 있음', '여유 있음'),
          'busy': ('지금은 부족', '지금은 다른 사용량 때문에 부족'),
          'over': ('GPU 초과', 'GPU 용량 초과, 느려질 수 있음'), 'unknown': ('', ''),
          'embed': ('번역 불가', '검색용 임베딩 모델이라 번역에 쓸 수 없음')}
MAX_ROWS = 8


def choice_rows(names, guide, context):
    """고를 수 있는 모델을 무거운 단계부터. 분류표에 없는 모델은 뒤에, 번역할 수 없는 임베딩은 맨 뒤에 둔다."""
    guide = guide or {}
    models, snapshot = guide.get('models') or {}, guide.get('snapshot') or {}
    order = {level[0]: index for index, level in enumerate(guide.get('levels') or ())}
    rows = []
    for name in names:
        info = models.get(str(name).casefold(), {})
        estimate = estimate_for(snapshot, name, info.get('memory_gb'), context)
        values = projection(snapshot.get('gpu'), estimate, same_model_loaded=is_loaded(snapshot, name))
        need = estimate.get('need_gib')
        # 막대는 100%에서 멈추지만 글은 넘친 만큼 그대로 보여 준다.
        percent = need / values['total_gib'] * 100 if need and values['available'] else None
        gpu = '' if not need else f'{need:.1f} GiB' + ('' if percent is None else f' · {percent:.0f}%')
        speed = f"약 {estimate['tps']:.0f}토큰/초" if estimate.get('tps') else ''      # LLMfit이 아는 모델만
        state, detail = (' · '.join(filter(None, (text, speed))) for text in STATES[
            'embed' if info.get('kind') == 'embed' else load_state(values, estimate)])
        level = info.get('level', '')
        rows.append({'name': name, 'level': info.get('level_label', ''), 'model': model_display_name(name),
                     'roles': ', '.join(info.get('roles', ())) or ('분류 없음' if guide else ''),
                     'note': info.get('note', ''), 'gpu': gpu, 'percent': percent, 'state': state,
                     'detail': detail,
                     'order': (order.get(level, len(order) + bool(info)), -(need or 0), str(name))})
    return sorted(rows, key=lambda row: row['order'])


class ModelPicker:
    """선택한 모델의 한 줄 요약(막대 포함)과, 접을 수 있는 구획(section) 안의 분류표."""

    def __init__(self, parent, w, variable, section):
        self.variable, self.names, self.rows = variable, (), []
        self.guide = w._model_guide
        self.context = typical_context()
        # 요약은 표를 접어도 보이도록 구획 밖, 모델 선택 칸 바로 아래에 둔다.
        line = ttk.Frame(parent)
        line.pack(fill='x', pady=(6, 0), before=section.frame)
        self.bar = ttk.Progressbar(line, mode='determinate', maximum=100, length=120)
        self.bar.pack(side='left', padx=(0, 8))
        self.summary = ttk.Label(line, text='', style='Muted.TLabel', justify='left')
        self.summary.pack(side='left', fill='x', expand=True)
        wrap_to_parent(self.summary, inset=140, minimum=160)
        keys, titles, widths = zip(*COLUMNS)
        frame = tree_frame(section.body, keys, titles, widths, 1, keep=('level', 'gpu'))
        frame.pack(fill='x')
        self.table = frame.tree
        self.table.configure(selectmode='browse')
        self.table.bind('<<TreeviewSelect>>', self._picked, add='+')
        self.legend = ttk.Label(section.body, text='', style='Muted.TLabel', justify='left', wraplength=600)
        self.legend.pack(anchor='w', fill='x', pady=(4, 0))
        wrap_to_parent(self.legend)
        variable.trace_add('write', lambda *_: self._follow())
        w.model_pickers.append(self)
        self.render()

    def set_names(self, names):
        self.names = tuple(names)
        self.render()

    def set_guide(self, guide):
        self.guide = guide
        self.render()

    def render(self):
        self.rows = choice_rows(self.names, self.guide, self.context)
        self.table.delete(*self.table.get_children())
        for row in self.rows:
            self.table.insert('', 'end', iid=row['name'], values=[row[key] for key, _title, _width in COLUMNS])
        self.table.configure(height=max(1, min(MAX_ROWS, len(self.rows))))
        levels = ' · '.join(f'{label} {memory}' for _key, label, memory in (self.guide or {}).get('levels', ()))
        gpu = ((self.guide or {}).get('snapshot') or {}).get('gpu')
        self.legend.configure(text=(
            '모델 분류와 GPU를 확인하는 중...' if self.guide is None else
            f'줄을 누르면 그 모델을 씁니다. 단계는 실행 메모리 기준: {levels}. 예상 GPU는 번역 문맥 '
            f'{self.context // 1024}K 기준'
            + (f"이며 VRAM {gpu['total_gib']:.1f} GiB 중 비율입니다(지금 {gpu['total_gib'] - gpu['free_gib']:.1f} GiB 사용 중)."
               if gpu else '입니다. GPU 정보를 확인할 수 없어 비율은 표시하지 않습니다.')))
        self._follow()

    def _picked(self, _event):
        chosen = self.table.selection()
        if chosen and chosen[0] != self.variable.get():
            self.variable.set(chosen[0])

    def _follow(self):
        """선택 칸에서 고른 모델을 표와 요약에 반영한다."""
        row = next((row for row in self.rows if row['name'] == self.variable.get()), None)
        wanted = (row['name'],) if row else ()
        if self.table.selection() != wanted:
            self.table.selection_set(wanted)
        if row:
            self.table.see(row['name'])
        self.bar.configure(value=min(100, (row or {}).get('percent') or 0))
        self.summary.configure(text='' if row is None else ' · '.join(filter(None, (
            row['level'] and row['level'] + ' 단계', row['roles'],
            row['gpu'] and '예상 GPU ' + row['gpu'], row['detail']))))
