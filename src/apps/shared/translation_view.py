"""Studio Tools의 파일 번역 화면.

작은 창에서도 상태·진행률·시작/취소 버튼이 가려지지 않도록, 이 셋은 스크롤되지 않는
상단 고정 영역에 두고 설정과 결과는 그 아래 스크롤 영역에 둔다.

스크롤 영역은 차례로 이어지는 단계다: 1 원본 → 2 언어와 모델 → 3 세부 옵션(선택, 처음에는 접힘) → 결과.
"""
import tkinter as tk
from tkinter import ttk
from services.tools.languages import SOURCE_LABELS, TARGET_LABELS, LANGUAGES as _ALL

CODES={item.label:item.code for item in _ALL if item.target}
from .widgets import FieldGrid, FoldGroup, OptionList, note, text_box, set_text, status_line, ScrollArea, wrap_to_parent, stage_badge
from .glossary_editor import GlossaryEditor
from .model_picker import ModelPicker
from .reference_picker import ReferencePicker

KINDS={'자동 감지':'auto','일반 문서':'general','소설':'novel','대본 / 대사':'script',
       '자막':'subtitle','코드 포함 문서':'code','구조화 데이터':'structured'}
STYLES={'원문 충실':'faithful','자연스러운 번역':'natural','자막용 간결 번역':'concise'}
LANGUAGES=TARGET_LABELS


def _variables(w):
    w.translation_path=tk.StringVar(master=w.root)
    w.translation_output=tk.StringVar(master=w.root)
    w.translation_model=tk.StringVar(master=w.root)
    w.translation_kind=tk.StringVar(master=w.root,value='자동 감지')
    w.translation_style=tk.StringVar(master=w.root,value='자연스러운 번역')
    w.translation_language=tk.StringVar(master=w.root,value='한국어')
    w.translation_source_language=tk.StringVar(master=w.root,value='자동 감지')
    w.translation_stage=tk.BooleanVar(master=w.root,value=False)
    w.translation_resume=tk.BooleanVar(master=w.root,value=True)
    w.translation_keep_failed=tk.BooleanVar(master=w.root,value=True)
    w.translation_precise=tk.BooleanVar(master=w.root,value=False)
    w.translation_shared=tk.BooleanVar(master=w.root,value=True)
    w.translation_auto_term_review=tk.BooleanVar(master=w.root,value=False)
    w.translation_translate_name=tk.BooleanVar(master=w.root,value=False)
    w.translation_translate_dirs=tk.BooleanVar(master=w.root,value=False)
    # 파일을 고를 때마다 정한다: 자막·영상·음성·폴더는 켬, 일반 문서는 끔(저장하지 않는 파일별 선택)
    w.translation_main_name=tk.BooleanVar(master=w.root,value=True)
    w.translation_progress=tk.DoubleVar(master=w.root,value=0)
    w.translation_status=tk.StringVar(master=w.root,value='번역할 파일이나 폴더를 선택하세요.')


def build(parent,w,toolbar=None):
    from .translation_controller import DOCUMENT_PATTERN,friendly_error     # 컨트롤러가 이 모듈을 먼저 읽는다
    _variables(w)

    # ── 상단 고정: 실행 버튼(도구 목록 줄) · 상태 · 진행률 ──
    header=ttk.Frame(parent);header.pack(fill='x',pady=(0,8))
    actions=toolbar if toolbar is not None else ttk.Frame(header)
    if toolbar is None:
        actions.pack(fill='x',pady=(0,8))
    w.translation_status_label=status_line(header,w.translation_status)
    bar=ttk.Frame(header)          # 진행 막대는 번역을 처음 시작할 때 나타난다
    w.translation_progress_row=bar
    w.translation_stage_badge=stage_badge(bar)      # 여러 단계 작업이면 막대 앞에 '2/4 단계 · 구간 번역'
    w.translation_progress_bar=ttk.Progressbar(bar,variable=w.translation_progress,maximum=100,
                                               mode='determinate')
    w.translation_progress_bar.pack(side='left',fill='x',expand=True)
    w.translation_progress_label=ttk.Label(bar,text='',style='Muted.TLabel')
    w.translation_progress_label.pack(side='left',padx=(8,0))
    w.translation_start_button=ttk.Button(actions,text='번역 시작',style='Accent.TButton',
                                           command=w.start_translation)
    w.translation_start_button.pack(side='left')
    w.translation_cancel_button=ttk.Button(actions,text='취소',state='disabled',
                                            command=w.cancel_translation)
    w.translation_cancel_button.pack(side='left',padx=(6,0))
    w.translation_open_button=ttk.Button(actions,text='결과 열기',state='disabled',
                                          command=w.open_translation_folder)
    w.translation_open_button.pack(side='left',padx=(6,0))

    # ── 스크롤 영역 ──
    scroller=ScrollArea(parent);w.page_scrolls['tools.translate']=scroller
    body=scroller.body
    # 구획마다 접을 수 있고, 접은 상태는 다음에도 기억한다(실행 단추·진행률은 위에 늘 보인다).
    folds=w.translation_folds=FoldGroup(on_change=w.translation_folds_changed)

    # ── 1단계: 원본. 결과는 원본 옆에 자동으로 만든다. ──
    basic=folds.step(body,'source','원본',number=1).body
    pick=ttk.Frame(basic);pick.pack(fill='x')
    ttk.Button(pick,text='파일 선택…',style='Accent.TButton',command=w.choose_translation_file).pack(side='left')
    ttk.Button(pick,text='폴더 선택…',command=w.choose_translation_folder).pack(side='left',padx=(6,8))
    path_entry=ttk.Entry(pick,textvariable=w.translation_path)
    path_entry.pack(side='left',fill='x',expand=True)
    path_entry.bind('<Return>',lambda _e:w.analyze_translation_file())
    w.translation_destination=ttk.Label(basic,text='',style='Muted.TLabel',justify='left',wraplength=600)
    w.translation_destination.pack(anchor='w',fill='x',pady=(8,0));wrap_to_parent(w.translation_destination,inset=40)
    w.translation_reference=ReferencePicker(basic,w,key='tools.translate.reference',pattern=DOCUMENT_PATTERN,
        target=w.translation_language,friendly=friendly_error,on_change=w.update_translation_steps)

    # ── 2단계: 무엇으로 어떻게 번역할지 ──
    setup=folds.step(body,'setup','언어와 모델',number=2).body
    fields=FieldGrid(setup)
    fields.choice('원문 언어',w.translation_source_language,SOURCE_LABELS)
    fields.choice('번역 언어',w.translation_language,LANGUAGES)
    fields.choice('콘텐츠 유형',w.translation_kind,tuple(KINDS))
    fields.choice('번역 목적',w.translation_style,tuple(STYLES))
    row=ttk.Frame(setup);row.pack(fill='x',pady=(8,0),padx=5)
    ttk.Label(row,text='모델').pack(side='left')
    # 새로고침 버튼을 먼저 오른쪽에 두어 긴 모델 이름이 버튼을 밀어내지 않게 한다.
    ttk.Button(row,text='↻',width=3,command=w.refresh_translation_models).pack(side='right',padx=(4,0))
    w.translation_model_box=ttk.Combobox(row,textvariable=w.translation_model,values=(),state='readonly',width=12)
    w.translation_model_box.pack(side='left',fill='x',expand=True,padx=(6,0))
    w.translation_model_picker=ModelPicker(setup,w,w.translation_model,
        folds.add(setup,'models','설치된 모델 비교 · 예상 GPU',expanded=False,padding=8,pady=(8,0)),on_render=w._translation_rebind)

    # ── 3단계: 세부 옵션. 기본값으로 충분하면 열 필요가 없다. 바꾼 값은 다음에도 기억한다. ──
    detail=folds.step(body,'options','세부 옵션 (선택)',number=3,expanded=False,separate=True).body
    w.translation_advanced=detail
    options=w.translation_options=OptionList()
    saving=options.group(detail,'저장 위치와 이름')
    row=ttk.Frame(detail);row.pack(fill='x',pady=(4,0),before=saving.frame)
    ttk.Label(row,text='결과 위치').pack(side='left')
    ttk.Button(row,text='원본 옆',command=lambda:w.translation_output.set('')).pack(side='right',padx=(5,0))
    ttk.Button(row,text='변경',command=w.choose_translation_output).pack(side='right',padx=(5,0))
    ttk.Entry(row,textvariable=w.translation_output).pack(side='left',fill='x',expand=True,padx=(6,0))
    options.watch('결과 위치',w.translation_output)
    options.add(saving,'번역본을 원본 이름으로 저장',w.translation_main_name,
                '번역본이 원본 파일 이름을 쓰고, 원본은 "이름.<원문 언어>.확장자"(모르면 .og)로 이름을 바꿔 보관합니다. '
                '영상·음성은 번역 자막이 "영상.srt", 원어 자막이 "영상.<원어>.srt"가 됩니다. '
                '자막·영상·음성 파일과 폴더를 고르면 켜지고 일반 문서는 꺼집니다.',watch=False)
    options.add(saving,'파일 이름도 번역',w.translation_translate_name,
                '결과 파일 이름을 번역합니다(예: 霧の旧市街.json → 안개의 구시가지.json). 이름 속 번호·코드는 그대로 두고, '
                '폴더는 파일 이름만 바꿉니다(하위 폴더 이름은 그대로). 켜면 "번역본을 원본 이름으로 저장"은 '
                '일반 파일에 쓰지 않고 원본은 그대로 둡니다.')
    options.add(saving,'폴더 이름도 번역',w.translation_translate_dirs,
                '폴더를 고른 경우: 결과 폴더("폴더명.ko") 안의 하위 폴더 이름도 번역합니다. 원본 폴더는 그대로 둡니다. '
                '영상·음성은 결과 폴더에 사본(이름 번역을 켜면 번역 이름)과 자막을 함께 둡니다.')
    quality=options.group(detail,'번역 품질')
    options.add(quality,'폴더 전체를 한 작품으로 번역',w.translation_shared,
                '폴더를 고른 경우: 용어·인물·문체를 모든 파일이 공유하고, 이름 순서(1장→2장→10장)로 앞 파일의 '
                '줄거리를 이어받습니다. 서로 관계없는 파일 묶음이면 끄세요.')
    options.add(quality,'정밀 모드 (느림)',w.translation_precise,
                '추론(thinking)을 지원하는 모델에서 모든 줄의 관용구·뉘앙스를 더 검토합니다. 끄면 일반 교정 후에도 남은 '
                '문제 중 일부만 추론으로 다시 번역합니다.')
    options.add(quality,'번역 후 AI 용어 검토 자동 진행 (느림)',w.translation_auto_term_review,
                '번역을 시작하기 전에 정한 용어(인명·지명 등)를 원문과 함께 검토하고 불확실한 항목만 추론해 고친 뒤 번역하고, '
                '번역 중 새로 생긴 용어는 끝난 뒤 검토해 그 용어가 든 줄만 다시 번역합니다. 바꾼 용어는 [용어 사전 수정] 탭에 '
                '"적용됨"으로 표시됩니다.')
    options.add(quality,'[지문]도 번역',w.translation_stage,
                '대본의 [괄호 지문] 줄도 번역합니다.')
    recovery=options.group(detail,'중단·실패했을 때')
    options.add(recovery,'중단한 번역 이어하기',w.translation_resume,
                '같은 파일·설정이면 완료한 부분부터 다시 시작합니다.')
    options.add(recovery,'실패한 구간은 원문 유지',w.translation_keep_failed,
                '끝까지 검증을 통과하지 못한 줄만 원문으로 두고 계속합니다. 완료 후 줄 번호를 알려 줍니다.')
    glossary=folds.add(detail,'glossary','고정 용어집',pady=(10,0)).body
    note(glossary,'한 줄에 "원문 = 번역". 인명·핵심 용어는 반드시 이 번역을 씁니다. 예: 佐藤 = 사토')
    w.translation_glossary_text=text_box(glossary,height=6,expand=False,scroll=True)
    w.translation_glossary_text.configure(state='normal')   # 사용자가 입력하는 칸

    preview=folds.step(body,'preview','결과 확인',hint='미리보기 · 검토 · 용어 수정')
    notebook=ttk.Notebook(preview.body);notebook.pack(fill='x')
    original=ttk.Frame(notebook);translated=ttk.Frame(notebook);memory=ttk.Frame(notebook)
    notebook.add(original,text='원본');notebook.add(translated,text='번역본')
    notebook.add(memory,text='문서 메모리 · 검토')
    terms=ttk.Frame(notebook,padding=8);notebook.add(terms,text='용어 사전 수정')
    w.translation_terms_editor=GlossaryEditor(terms,w.root,on_apply=w.apply_translation_terms,
                                              on_review=w.review_translation_terms)
    w.translation_source_text=text_box(original,height=12,scroll=True)
    w.translation_result_text=text_box(translated,height=12,scroll=True)
    w.translation_memory_text=text_box(memory,height=12,scroll=True)
    w.translation_tabs=notebook
    set_text(w.translation_source_text,'선택한 파일의 앞부분(폴더는 파일 목록)이 표시됩니다.')
    set_text(w.translation_result_text,'번역 결과가 표시됩니다.')
    set_text(w.translation_memory_text,'번역을 완료하면 요약·문체·용어집과 검토가 필요한 줄을 보여 줍니다.')
    for variable in (w.translation_path,w.translation_language,w.translation_output,w.translation_model,
                     w.translation_main_name,w.translation_translate_name):
        variable.trace_add('write',lambda *_:w.update_translation_destination())
    for variable in (w.translation_path,w.translation_source_language,w.translation_language,w.translation_model,
                     *options.variables()):
        variable.trace_add('write',lambda *_:w.update_translation_steps())
    w.update_translation_destination()
    w.update_translation_steps()
    scroller.bind_content()
