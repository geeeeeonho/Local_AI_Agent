"""Studio Tools의 자막 만들기 화면.

번역 화면과 같은 배치: 실행 버튼은 '← 도구 목록' 줄, 상태·진행률은 고정 영역, 나머지는 스크롤.
기본은 파일을 고르고 [자막 만들기]만 누르면 된다. 번역 자막, 품질, 줄 길이는 필요할 때 바꾼다.

화면은 차례로 이어지는 세 단계다. 1단계에서 자막의 출발점을 셋 중 하나로 고르고(서로 고르는 것이지
이어지는 것이 아니다), 2단계 검수와 3단계 번역은 그 결과에 이어서 한다.
  1 자막 원본: 음성만으로 새로 만들기 · 대본으로 시간 맞추기 · 기존 자막 다듬기
  2 검수: 1단계에서 고른 방식에 맞는 검수 선택지만 보인다
  3 번역 (선택)
"""
import tkinter as tk
from tkinter import ttk

from core.tools import speech
from services.tools.languages import SOURCE_LABELS, TARGET_LABELS
from .translation_view import STYLES
from .widgets import (FieldGrid, FoldGroup, OptionList, ScrollArea, SideBySide, note, set_text, stage_badge,
                      status_line, text_box, wrap_to_parent)
from .glossary_editor import GlossaryEditor
from .model_picker import ModelPicker
from .reference_picker import ReferencePicker

FORMATS = {'SRT (가장 널리 쓰임)': ('srt',), 'WebVTT (웹·유튜브)': ('vtt',), 'SRT + WebVTT': ('srt', 'vtt')}
QUALITIES = {'최고 정확도 (정밀 단어 시각 · 느림)': 'best', '균형': 'balanced', '빠름': 'fast'}
LINES = {'2줄 (표준)': 2, '1줄': 1}
MODEL_LABELS = {item.label: item.key for item in speech.MODELS}
MEDIA_PATTERN = ' '.join('*' + suffix for suffix in sorted(speech.MEDIA))
# 1단계 자막 원본: (key, 단추 글, 고르면 보이는 한 줄 설명). key는 controller.subtitle_source_kind()와 같다.
SOURCE_KINDS = (
    ('make', '음성만으로 새로 만들기', '영상·음성을 음성 인식으로 받아 적어 자막을 만듭니다.'),
    ('script', '대본으로 시간 맞추기', '글은 가지고 있는 대본 그대로 쓰고, 시각만 음성에서 찾아 맞춥니다.'),
    ('review', '기존 자막 다듬기', '이미 시각이 있는 자막(.srt·.vtt)의 싱크와 끊김·겹침을 고칩니다.'),
)


def _variables(w):
    root = w.root
    w.subtitle_path = tk.StringVar(master=root)
    w.subtitle_script = tk.StringVar(master=root)        # 대본 파일(선택, 파일 하나일 때만)
    w.subtitle_mode = tk.StringVar(master=root, value='make')   # 'make' 새로 만들기 · 'review' 기존 자막 검수
    w.subtitle_resync_sync = tk.BooleanVar(master=root, value=True)
    w.subtitle_resync_fix = tk.BooleanVar(master=root, value=True)
    w.subtitle_language = tk.StringVar(master=root, value='자동 감지')
    w.subtitle_format = tk.StringVar(master=root, value=tuple(FORMATS)[0])
    w.subtitle_model = tk.StringVar(master=root)
    w.subtitle_translate = tk.BooleanVar(master=root, value=False)
    w.subtitle_main_name = tk.BooleanVar(master=root, value=True)
    w.subtitle_translate_name = tk.BooleanVar(master=root, value=False)
    w.subtitle_translate_dirs = tk.BooleanVar(master=root, value=False)
    w.subtitle_target = tk.StringVar(master=root, value='한국어')
    w.subtitle_llm = tk.StringVar(master=root)
    w.subtitle_style = tk.StringVar(master=root, value='자연스러운 번역')
    w.subtitle_quality = tk.StringVar(master=root, value=tuple(QUALITIES)[0])
    w.subtitle_vad = tk.BooleanVar(master=root, value=True)
    w.subtitle_keep_sounds = tk.BooleanVar(master=root, value=False)
    w.subtitle_gpu = tk.BooleanVar(master=root, value=True)
    w.subtitle_sensitive = tk.BooleanVar(master=root, value=False)
    w.subtitle_auto_review = tk.BooleanVar(master=root, value=True)
    w.subtitle_restore = tk.BooleanVar(master=root, value=True)
    w.subtitle_auto_term_review = tk.BooleanVar(master=root, value=False)
    w.subtitle_lines = tk.StringVar(master=root, value=tuple(LINES)[0])
    w.subtitle_chars = tk.StringVar(master=root, value='자동')
    w.subtitle_progress = tk.DoubleVar(master=root, value=0)
    w.subtitle_status = tk.StringVar(master=root, value='자막을 만들 영상이나 음성 파일을 선택하세요.')
    w.subtitle_engine_text = tk.StringVar(master=root, value='음성 인식 엔진 확인 중…')


def build(parent, w, toolbar=None):
    from .translation_controller import friendly_error      # 컨트롤러가 이 모듈을 먼저 읽는다
    _variables(w)
    w._subtitle_files = []

    # ── 상단 고정: 실행 버튼 · 상태 · 진행률 ──
    header = ttk.Frame(parent); header.pack(fill='x', pady=(0, 8))
    actions = toolbar if toolbar is not None else ttk.Frame(header)
    if toolbar is None:
        actions.pack(fill='x', pady=(0, 8))
    w.subtitle_status_label = status_line(header, w.subtitle_status)
    bar = ttk.Frame(header)
    w.subtitle_progress_row = bar
    w.subtitle_stage_badge = stage_badge(bar)
    ttk.Progressbar(bar, variable=w.subtitle_progress, maximum=100, mode='determinate').pack(
        side='left', fill='x', expand=True)
    w.subtitle_progress_label = ttk.Label(bar, text='', style='Muted.TLabel')
    w.subtitle_progress_label.pack(side='left', padx=(8, 0))
    w.subtitle_start_button = ttk.Button(actions, text='자막 만들기', style='Accent.TButton',
                                         command=w.start_subtitles, state='disabled')
    w.subtitle_start_button.pack(side='left')
    w.subtitle_cancel_button = ttk.Button(actions, text='취소', state='disabled', command=w.cancel_subtitles)
    w.subtitle_cancel_button.pack(side='left', padx=(6, 0))
    w.subtitle_open_button = ttk.Button(actions, text='결과 열기', state='disabled',
                                        command=w.open_subtitle_folder)
    w.subtitle_open_button.pack(side='left', padx=(6, 0))

    scroller = ScrollArea(parent); w.page_scrolls['tools.subtitles'] = scroller
    body = scroller.body

    # 구획마다 접을 수 있고, 접은 상태는 다음에도 기억한다(실행 단추·진행률은 위에 늘 보인다).
    folds = w.subtitle_folds = FoldGroup(on_change=w.subtitle_folds_changed)

    # ── 1단계: 자막 원본. 셋 중 하나를 고른다(고른 단추만 채워지고, 필요한 구획만 보인다). ──
    start = folds.step(body, 'start', '자막 원본', number=1)
    first = start.body
    kinds = ttk.Frame(first); kinds.pack(fill='x')
    w.subtitle_mode_switch = {}
    for column, (key, text, _hint) in enumerate(SOURCE_KINDS):
        button = ttk.Button(kinds, text=text, style='Mode.TButton',
                            command=lambda key=key: w.choose_subtitle_source_kind(key))
        button.grid(row=0, column=column, sticky='ew', padx=(0 if column == 0 else 6, 0))
        kinds.columnconfigure(column, weight=1, uniform='kind')
        w.subtitle_mode_switch[key] = button
    w.subtitle_kind_hint = ttk.Label(first, text='', style='Mode.TLabel', justify='left', wraplength=600)
    w.subtitle_kind_hint.pack(anchor='w', fill='x', pady=(6, 6)); wrap_to_parent(w.subtitle_kind_hint, inset=40)
    # 영상·음성 파일(왼쪽)과 대본(오른쪽, '대본으로 시간 맞추기'일 때만)을 나란히. 좁은 창에서는 위아래로 쌓는다.
    side = w.subtitle_source_side = SideBySide(first, pady=0)
    source_section = folds.add(side.frame, 'source', '영상 · 음성 파일', place=False)
    w.subtitle_source_section = source_section
    side.add(source_section.frame)
    basic = source_section.body
    pick = ttk.Frame(basic); pick.pack(fill='x')
    ttk.Button(pick, text='파일 선택…', style='Accent.TButton',
               command=w.choose_subtitle_files).pack(side='left')
    ttk.Button(pick, text='폴더 선택…', command=w.choose_subtitle_folder).pack(side='left', padx=(6, 8))
    entry = ttk.Entry(pick, textvariable=w.subtitle_path)
    entry.pack(side='left', fill='x', expand=True)
    entry.bind('<Return>', lambda _e: w.analyze_subtitle_input())
    w.subtitle_destination = ttk.Label(basic, text='', style='Muted.TLabel', justify='left', wraplength=600)
    w.subtitle_destination.pack(anchor='w', fill='x', pady=(8, 6)); wrap_to_parent(w.subtitle_destination, inset=40)
    row = ttk.Frame(basic); row.pack(fill='x', pady=(2, 0))
    ttk.Label(row, text='음성 언어').pack(side='left')
    ttk.Combobox(row, textvariable=w.subtitle_language, values=SOURCE_LABELS, state='readonly',
                 width=10).pack(side='left', padx=(6, 12))
    ttk.Label(row, text='형식').pack(side='left')
    ttk.Combobox(row, textvariable=w.subtitle_format, values=tuple(FORMATS), state='readonly',
                 width=12).pack(side='left', fill='x', expand=True, padx=(6, 0))
    row = ttk.Frame(basic); row.pack(fill='x', pady=(6, 0))
    ttk.Label(row, text='인식 모델').pack(side='left')
    ttk.Button(row, text='↻', width=3, command=w.refresh_subtitle_status).pack(side='right', padx=(4, 0))
    if 'models' in w.spec.pages:      # 모델 설치·삭제는 Models 화면이 맡는다
        ttk.Button(row, text='모델 관리 →', command=w.open_speech_models).pack(side='right', padx=(4, 0))
    w.subtitle_model_box = ttk.Combobox(row, textvariable=w.subtitle_model, values=(), state='readonly')
    w.subtitle_model_box.pack(side='left', fill='x', expand=True, padx=(6, 0))
    engine_label = ttk.Label(basic, textvariable=w.subtitle_engine_text, style='Muted.TLabel',
                             justify='left', wraplength=600)
    engine_label.pack(anchor='w', fill='x', pady=(6, 0)); wrap_to_parent(engine_label, inset=40)

    # 대본이 이미 있으면: 글은 대본 그대로, 시각만 음성 인식으로 맞춘다.
    script_section = folds.add(side.frame, 'script', '대본', place=False)
    side.add(script_section.frame)
    script = script_section.body
    # 진행 방식 두 가지를 서로 다른 단추로: 번호·이름·한 줄 설명이 다르고, 고른 방식은 채운 단추로 바뀐다.
    w.subtitle_mode_buttons = {}
    for key, name, hint, command in (
            ('home', '한 폴더 — 대본과 영상이 함께', '대본 폴더 안의 영상·음성과 짝지어 바로 준비합니다.',
             w.choose_subtitle_script_home),
            ('split', '따로 — 대본 폴더만 고르기', '영상·음성 폴더는 왼쪽 [폴더 선택…]에서 따로 고릅니다.',
             w.choose_subtitle_script_folder)):
        way = ttk.Frame(script); way.pack(fill='x', pady=(0, 6))
        button = ttk.Button(way, text=name + ' …', style='Mode.TButton', command=command)
        button.pack(fill='x')
        hint_label = ttk.Label(way, text=hint, style='Muted.TLabel', justify='left', wraplength=400)
        hint_label.pack(anchor='w', padx=(4, 0), pady=(2, 0)); wrap_to_parent(hint_label, inset=10, minimum=200)
        w.subtitle_mode_buttons[key] = button
    row = ttk.Frame(script); row.pack(fill='x', pady=(2, 0))
    ttk.Entry(row, textvariable=w.subtitle_script).pack(side='left', fill='x', expand=True)
    w.subtitle_mode_buttons['file'] = ttk.Button(row, text='대본 파일 하나…', command=w.choose_subtitle_script)
    w.subtitle_mode_buttons['file'].pack(side='left', padx=(6, 0))
    ttk.Button(row, text='지우기', command=lambda: w.subtitle_script.set('')).pack(side='left', padx=(6, 0))
    w.subtitle_mode_label = ttk.Label(script, text='', style='Mode.TLabel')
    w.subtitle_mode_label.pack(anchor='w', pady=(6, 0))
    w.subtitle_script_summary = ttk.Label(script, text='', justify='left', wraplength=400)
    w.subtitle_script_summary.pack(anchor='w', fill='x', pady=(6, 0))
    wrap_to_parent(w.subtitle_script_summary, inset=10, minimum=200)
    label = ttk.Label(script, text='자막 글은 대본 그대로, 시각만 음성에서 맞춥니다. 같은 이름끼리 짝짓고(1화.mp4 ↔ '
                                   '1화.txt) 대본 한 줄은 새 자막에서 시작하며 [괄호] 지문 줄은 뺍니다. 같은 이름의 자막은 '
                                   '"영상.<언어>.srt"(모르면 .og)로 보관하고, 음성에서 찾지 못한 줄은 검토 목록에 알립니다.',
                      style='Muted.TLabel', justify='left', wraplength=400)
    label.pack(anchor='w', fill='x', pady=(6, 0)); wrap_to_parent(label, inset=10, minimum=200)

    # ── 2단계: 검수. 1단계에서 고른 방식에 맞는 선택지만 보인다(apply_subtitle_mode). ──
    check = folds.step(body, 'check', '검수', number=2).body
    w.subtitle_checks = {'make': OptionList(), 'review': OptionList()}
    # 새로 만들기 · 대본으로 시간 맞추기: 받아 적은 자막을 다듬는다.
    w.subtitle_check_make = ttk.Frame(check)
    grid = w.subtitle_checks['make'].group(w.subtitle_check_make)
    w.subtitle_checks['make'].add(grid, '만든 뒤 자동 검수', w.subtitle_auto_review,
           '자막을 만들자마자 문장 중간에서 잘린 조각 합치기, 어색한 끊김 옮기기, 줄 나눔·겹침 고치기를 하고, 번역은 '
           '고친 자막으로 합니다. 고친 곳은 [검토 · 정리 내역]에 적습니다.')
    w.subtitle_checks['make'].add(grid, 'AI 인식 교정 (대본·용어집 근거)', w.subtitle_restore,
           '대본이나 [파일 번역]의 용어집이 있으면, 번역 모델이 그것을 근거로 잘못 들은 이름·낱말을 찾아 확실한 것만 '
           '고칩니다. 애매한 곳은 고치지 않고 [검토 · 정리 내역]에 적습니다. 대본이 있으면 대본에 없는 말만 봅니다. '
           '근거가 없으면 하지 않습니다.')
    # 기존 자막 다듬기: 이미 시각이 있는 자막의 싱크 + 끊김·겹침
    w.subtitle_check_review = ttk.Frame(check)
    grid = w.subtitle_checks['review'].group(w.subtitle_check_review)
    w.subtitle_checks['review'].add(grid, '싱크 다시 맞추기', w.subtitle_resync_sync,
           '자막과 이름이 같은 영상·음성(영상.srt·영상.ko.srt ↔ 영상.mp4)이 옆에 있으면, 인식 모델로 말소리를 찾아 '
           '전체 밀림·중간에 바뀌는 밀림(광고·편집본)·속도 차이(23.976↔25fps 등)를 고칩니다. 번역 자막에도 쓰고, '
           '음성과 같은 언어면 글자까지 맞춰 줄마다 시각을 다듬습니다.')
    w.subtitle_checks['review'].add(grid, '끊김·겹침 검수 교정', w.subtitle_resync_fix,
           '문장 중간에서 두세 낱말로 잘린 조각은 이웃과 합치고, 조사·관사·접속사 앞뒤의 어색한 경계는 자연스러운 곳으로 '
           '옮기며, 긴 줄·겹침·너무 짧은 표시를 자막 규칙대로 고칩니다. 영상 없이도 됩니다.')
    note(w.subtitle_check_review, '폴더를 고르면 원본 폴더는 그대로 두고 옆의 "폴더명.<번역 언어>"에 검수한 자막·번역 '
                                  '자막·영상 사본을 같은 구조로 둡니다. 파일을 고르면 그 자리에서 고치고(원래 자막은 '
                                  '"이름.og.srt"로 보관) 번역 자막은 옆에 둡니다. 무엇을 고쳤는지는 [검토 · 정리 내역]에 '
                                  '적습니다.')

    # ── 3단계: 번역 (선택). 기존 번역 도구(로컬 LLM)를 그대로 쓴다. ──
    link = folds.step(body, 'translate', '번역 (선택)', number=3).body
    translating = OptionList()
    translating.add(translating.group(link), '번역 자막도 함께 만들기', w.subtitle_translate,
           '원어 자막을 만든 뒤 [파일 번역] 도구로 번역하고, 번역 언어의 줄 길이 규칙으로 다시 나눕니다. '
           '원어 자막과 번역 자막을 모두 원본 옆에 저장합니다.')
    w.subtitle_translate_options = ttk.Frame(link)
    fields = FieldGrid(w.subtitle_translate_options)
    fields.choice('번역 언어', w.subtitle_target, TARGET_LABELS)
    fields.choice('번역 목적', w.subtitle_style, tuple(STYLES))
    row = ttk.Frame(w.subtitle_translate_options); row.pack(fill='x', pady=(6, 0))
    ttk.Label(row, text='번역 모델').pack(side='left')
    ttk.Button(row, text='↻', width=3, command=w.refresh_subtitle_llms).pack(side='right', padx=(4, 0))
    w.subtitle_llm_box = ttk.Combobox(row, textvariable=w.subtitle_llm, values=(), state='readonly')
    w.subtitle_llm_box.pack(side='left', fill='x', expand=True, padx=(6, 0))
    w.subtitle_llm_picker = ModelPicker(w.subtitle_translate_options, w, w.subtitle_llm,
        folds.add(w.subtitle_translate_options, 'models', '설치된 모델 비교 · 예상 GPU', expanded=False, padding=8, pady=(8, 0)),
        on_render=w._subtitle_rebind)
    w.subtitle_reference = ReferencePicker(
        w.subtitle_translate_options, w, key='tools.subtitles.reference', pattern='*.srt *.vtt',
        target=w.subtitle_target, friendly=friendly_error, on_change=w.update_subtitle_steps)
    grid = translating.group(w.subtitle_translate_options, '저장 이름과 용어')
    translating.add(grid, '번역 자막을 원본 이름으로 저장', w.subtitle_main_name,
           '번역 자막이 "영상.srt"가 되어 재생기가 바로 불러오고, 원어 자막은 "영상.<원어>.srt"(예: 영상.ja.srt)로 '
           '저장합니다. 끄면 원어 자막이 "영상.srt", 번역 자막이 "영상.<번역 언어>.srt"입니다.')
    translating.add(grid, '영상·음성 파일 이름도 번역', w.subtitle_translate_name,
           '번역 이름의 영상·음성 사본을 만들고 자막도 그 이름을 씁니다(재생기가 자막을 그대로 불러옴). 원본은 그대로 '
           '둡니다. 이름 속 번호·코드는 그대로 두고, 이미 번역 언어인 이름은 바꾸지 않습니다.')
    translating.add(grid, '폴더 이름도 번역', w.subtitle_translate_dirs,
           '폴더를 고른 경우: 결과는 원본 옆 "폴더명.<번역 언어>" 폴더에 같은 구조로 정리되고(원본 폴더는 그대로), '
           '그 안의 하위 폴더 이름도 번역합니다.')
    translating.add(grid, '번역 후 AI 용어 검토 자동 진행 (느림)', w.subtitle_auto_term_review,
           '번역 전에 정한 용어를 검토하고 불확실한 항목만 추론해 고친 뒤 번역하고, 번역 중 새로 생긴 용어는 끝난 뒤 '
           '검토해 그 용어가 든 자막만 다시 번역합니다. 바꾼 용어는 [용어 사전 수정] 탭에 "적용됨"으로 표시됩니다.')
    w.subtitle_translate.trace_add('write', lambda *_: w.toggle_subtitle_translation())

    # 순서와 상관없는 세부 규칙: 처음에는 접혀 있고, 바꾼 항목은 제목 옆에 적힌다.
    advanced = folds.step(body, 'rules', '인식 · 자막 세부 규칙 (선택)', expanded=False, separate=True).body
    options = w.subtitle_rules = OptionList()
    fields = FieldGrid(advanced)
    for title, variable, values in (
            ('인식 품질', w.subtitle_quality, tuple(QUALITIES)), ('최대 줄 수', w.subtitle_lines, tuple(LINES)),
            ('줄 글자 수', w.subtitle_chars, ('자동',) + tuple(str(n) for n in range(10, 61, 2)))):
        fields.choice(title, variable, values)
        options.watch(title, variable)
    note(advanced, '줄 글자 수 자동: 한국어·중국어 16, 일본어 13, 영어 등 42자')
    grid = options.group(advanced, '음성 인식')
    options.add(grid, '음성 구간 감지(VAD)', w.subtitle_vad,
           '말소리가 없는 구간을 먼저 걸러 내 무음·음악에서 문장을 지어내는 현상을 크게 줄입니다.')
    options.add(grid, '작은 목소리 우선 (누락 줄이기)', w.subtitle_sensitive,
           '말소리 감지를 더 민감하게 합니다. 작게 말하거나 다른 언어가 섞인 영상에서 빠지는 대사가 줄지만, '
           '깨끗한 녹음은 오히려 인식이 조금 나빠질 수 있어 기본은 꺼 둡니다.')
    options.add(grid, '효과음·음악 표기 유지', w.subtitle_keep_sounds,
           '[음악] (박수) ♪ 같은 소리 묘사를 자막에 남깁니다(청각 장애인용 자막). 끄면 대사만 남깁니다.')
    options.add(grid, 'GPU 사용', w.subtitle_gpu,
           'NVIDIA GPU 빌드가 있으면 사용하고, 실패하면 자동으로 CPU로 다시 실행합니다.')
    hint = folds.add(advanced, 'hint', '용어 힌트', pady=(10, 0)).body
    note(hint, '등장인물·고유명사·전문 용어를 적으면 그 철자로 받아 적을 확률이 높아집니다. '
               '예: 사토 유키, LocalAI, 쿠버네티스')
    w.subtitle_prompt_text = text_box(hint, height=2, expand=False)
    w.subtitle_prompt_text.configure(state='normal')

    preview_section = folds.step(body, 'preview', '결과 확인', hint='미리보기 · 검토 · 용어 수정')
    notebook = ttk.Notebook(preview_section.body); notebook.pack(fill='x')
    preview, translated, report = ttk.Frame(notebook), ttk.Frame(notebook), ttk.Frame(notebook)
    notebook.add(preview, text='자막'); notebook.add(translated, text='번역 자막')
    notebook.add(report, text='검토 · 정리 내역')
    terms = ttk.Frame(notebook, padding=8); notebook.add(terms, text='용어 사전 수정')
    w.subtitle_terms_editor = GlossaryEditor(
        terms, w.root, on_apply=w.apply_subtitle_terms, on_review=w.review_subtitle_terms,
        remember_label='고정 용어집에도 추가([파일 번역]과 함께 쓰며 다음 번역에도 적용)')
    w.subtitle_preview_text = text_box(preview, height=12, scroll=True)
    w.subtitle_translated_text = text_box(translated, height=12, scroll=True)
    w.subtitle_report_text = text_box(report, height=12, scroll=True)
    w.subtitle_tabs = notebook
    set_text(w.subtitle_preview_text, '만든 자막이 여기에 표시됩니다. 인식 중에는 받아 적는 문장이 차례로 나타납니다.')
    set_text(w.subtitle_translated_text, '[번역 자막도 함께 만들기]를 켜면 번역 자막이 표시됩니다.')
    set_text(w.subtitle_report_text, '확인이 필요한 자막(인식 확신도 낮음, 읽기 속도 빠름)과 '
                                     '자동으로 지운 반복·환각 문장을 보여 줍니다.')
    for variable in (w.subtitle_path, w.subtitle_script, w.subtitle_translate_name, w.subtitle_translate_dirs,
                     w.subtitle_model, w.subtitle_translate, w.subtitle_llm, w.subtitle_main_name,
                     w.subtitle_target, w.subtitle_format, w.subtitle_language):
        variable.trace_add('write', lambda *_: w.update_subtitle_destination())
    w.subtitle_mode.trace_add('write', lambda *_: w.apply_subtitle_mode())
    w.subtitle_script.trace_add('write', lambda *_: w.subtitle_script_changed())
    for variable in (w.subtitle_path, w.subtitle_translate, w.subtitle_target, w.subtitle_llm,
                     *options.variables(), *w.subtitle_checks['make'].variables(),
                     *w.subtitle_checks['review'].variables()):
        variable.trace_add('write', lambda *_: w.update_subtitle_steps())
    w.toggle_subtitle_translation()
    w.apply_subtitle_mode()
    scroller.bind_content()
