"""도구 화면의 모델 선택 칸 아래에 붙는 모델 비교표와 예상 GPU 사용량.

모델 선택 칸에는 이름만 나와서, 그 모델이 어느 등급·용도인지와 이 PC의 GPU에 올라가는지는 Models 화면에
가야 알 수 있었다. 설치된 모델을 Models 화면과 같은 단계로 묶어 나열하고, 줄을 누르면 그 모델이 선택된다.
"""
from tkinter import ttk

from services.models.advisor import estimate_for, is_loaded, load_state, projection
from services.tools.translation import typical_context
from .models_view import model_display_name
from .widgets import wrap_to_parent

#: load_state -> 표에 쓰는 짧은 글, 요약에 쓰는 설명
STATES = {'loaded': ('적재됨', '지금 GPU에 적재됨'), 'fits': ('여유 있음', '여유 있음'),
          'busy': ('지금은 부족', '지금은 다른 사용량 때문에 부족'),
          'over': ('GPU 초과', 'GPU 용량 초과, 느려질 수 있음'), 'unknown': ('', ''),
          'embed': ('번역 불가', '검색용 임베딩 모델이라 번역에 쓸 수 없음')}


def choice_rows(names, guide, context):
    """고를 수 있는 모델을 무거운 단계부터. 분류표에 없는 모델은 뒤에, 번역할 수 없는 임베딩은 맨 뒤에 둔다."""
    guide = guide or {}
    models, snapshot = guide.get('models') or {}, guide.get('snapshot') or {}
    levels = {key: (index, f'{label} 단계 · {memory}')
              for index, (key, label, memory) in enumerate(guide.get('levels') or ())}
    rows = []
    for name in names:
        info = models.get(str(name).casefold(), {})
        estimate = estimate_for(snapshot, name, info.get('memory_gb'), context)
        values = projection(snapshot.get('gpu'), estimate, same_model_loaded=is_loaded(snapshot, name))
        need = estimate.get('need_gib')
        # 막대는 100%에서 멈추지만 글은 넘친 만큼 그대로 보여 준다.
        percent = need / values['total_gib'] * 100 if need and values['available'] else None
        gpu = '' if not need else f'{need:.1f} GiB' + ('' if percent is None else f' · {percent:.0f}%')
        embed = info.get('kind') == 'embed'
        load = 'embed' if embed else load_state(values, estimate)
        speed = f"약 {estimate['tps']:.0f}토큰/초" if estimate.get('tps') else ''      # LLMfit이 아는 모델만
        state, detail = (' · '.join(filter(None, (text, speed))) for text in STATES[load])
        order, heading = levels.get(info.get('level'), (
            len(levels) + embed, '번역에 쓰지 않는 모델' if embed else '분류표에 없는 모델' if guide else '설치된 모델'))
        rows.append({'name': name, 'level': info.get('level_label', ''), 'heading': heading,
                     'model': model_display_name(name, limit=48), 'roles': ', '.join(info.get('roles', ())),
                     'note': info.get('note', ''), 'gpu': gpu, 'percent': percent, 'load': load,
                     'state': state, 'detail': detail, 'order': (order, -(need or 0), str(name))})
    return sorted(rows, key=lambda row: row['order'])


class ModelPicker:
    """선택한 모델의 한 줄 요약(막대 포함)과, 접을 수 있는 구획(section) 안의 비교표."""

    def __init__(self, parent, w, variable, section, *, on_render):
        self.variable, self.names, self.rows, self.buttons = variable, (), [], {}
        self.guide = w._model_guide
        self.context = typical_context()
        self._on_render = on_render          # 줄을 새로 만들면 화면이 휠 바인딩을 다시 건다
        # 요약은 표를 접어도 보이도록 구획 밖, 모델 선택 칸 바로 아래에 둔다.
        line = ttk.Frame(parent)
        line.pack(fill='x', pady=(8, 0), padx=5, before=section.frame)
        self.bar = ttk.Progressbar(line, mode='determinate', maximum=100, length=140)
        self.bar.pack(side='left', padx=(0, 8))
        self.summary = ttk.Label(line, text='', justify='left', wraplength=600)
        self.summary.pack(side='left', fill='x', expand=True)
        wrap_to_parent(self.summary, inset=160, minimum=160)
        self.table = ttk.Frame(section.body)
        self.table.pack(fill='x')
        self.table.columnconfigure(0, weight=1)
        self.legend = ttk.Label(section.body, text='', style='Muted.TLabel', justify='left', wraplength=600)
        self.legend.pack(anchor='w', fill='x', pady=(8, 0))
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
        for child in self.table.winfo_children():
            child.destroy()
        self.buttons, line, heading = {}, 0, None
        for row in self.rows:
            if row['heading'] != heading:
                heading = row['heading']
                ttk.Label(self.table, text=heading, style='Mode.TLabel').grid(
                    row=line, column=0, columnspan=4, sticky='w', pady=(8 if line else 0, 0))
                line += 1
            self._row(line, row)
            line += 1
        gpu = ((self.guide or {}).get('snapshot') or {}).get('gpu')
        self.legend.configure(text=(
            '모델 분류와 GPU를 확인하는 중...' if self.guide is None else
            f'예상 GPU는 번역 문맥 {self.context // 1024}K 기준'
            + (f"이며 VRAM {gpu['total_gib']:.1f} GiB 중 비율입니다"
               f"(지금 {gpu['total_gib'] - gpu['free_gib']:.1f} GiB 사용 중)."
               if gpu else '입니다. GPU 정보를 확인할 수 없어 비율은 표시하지 않습니다.')))
        self._follow()
        self._on_render()

    def _row(self, line, row):
        cell = ttk.Frame(self.table)
        cell.grid(row=line, column=0, sticky='ew')
        usable = row['load'] != 'embed'
        # 라디오 단추라 키보드로도 고를 수 있고, 선택 칸과 같은 변수를 써서 늘 함께 움직인다.
        button = ttk.Radiobutton(cell, text=row['model'], value=row['name'], variable=self.variable,
                                 style='Pick.TRadiobutton', state='normal' if usable else 'disabled')
        button.pack(anchor='w')
        self.buttons[row['name']] = button
        parts = [cell]
        about = ' · '.join(filter(None, (row['roles'], row['note'])))
        if about:
            label = ttk.Label(cell, text=about, style='Muted.TLabel', justify='left', wraplength=300)
            label.pack(anchor='w', padx=(26, 0))
            wrap_to_parent(label, inset=30, minimum=160)
            parts.append(label)
        bar = ttk.Progressbar(self.table, mode='determinate', maximum=100, length=110,
                              value=min(100, row['percent'] or 0), style=row['load'] + '.Horizontal.TProgressbar')
        if row['percent'] is not None:
            bar.grid(row=line, column=1, padx=(10, 8))
        gpu = ttk.Label(self.table, text=row['gpu'])
        gpu.grid(row=line, column=2, sticky='e')
        state = ttk.Label(self.table, text=row['state'], style=row['load'] + '.Load.TLabel')
        state.grid(row=line, column=3, sticky='w', padx=(14, 0))
        if usable:
            for part in (*parts, bar, gpu, state):
                part.bind('<Button-1>', lambda _event: button.invoke(), add='+')

    def _follow(self):
        """선택 칸에서 고른 모델을 요약에 반영한다."""
        row = next((row for row in self.rows if row['name'] == self.variable.get()), None)
        self.bar.configure(value=min(100, (row or {}).get('percent') or 0),
                           style=(row['load'] if row else 'unknown') + '.Horizontal.TProgressbar')
        self.summary.configure(text='' if row is None else ' · '.join(filter(None, (
            row['level'] and row['level'] + ' 단계', row['roles'],
            row['gpu'] and '예상 GPU ' + row['gpu'], row['detail']))))
