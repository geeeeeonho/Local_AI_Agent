"""긴 작업(번역·자막·모델 설치)의 단계 목록.

계산은 core.progress(StagePlan·StageTracker)가 하고, 여기서는 작업마다 어떤 단계를 어떤
이름·비중으로 거치는지만 정한다. 화면은 작업을 시작할 때 여기서 단계 목록을 받아 StageTracker를
만들고, 서비스가 알리는 단계 키를 그대로 넣는다. 비중은 보통 걸리는 시간의 대략적인 몫이다.
"""
from core.progress import Stage, StagePlan

# 번역 중 구간 번역 밖에서 시간이 드는 단계(services.tools.translation.PHASES). 번역·자막 화면이 함께 쓴다.
TRANSLATE_PHASES = {'recovery': '보류 구간 복구', 'pre_review': '번역 전 용어 검토(선별 추론)', 'audit_think': '마무리 검수 · 문제 줄 추론 재번역',
                    'audit': '마무리 검수 · 문제 줄 다시 번역', 'repair': '마무리 · 남은 원문 조각 고치기',
                    'verify': '저장 전 검사', 'prepare': '폴더 요약·용어 준비',
                    'reference': '이전 회차 읽기 · 줄거리와 이름 표기'}
STAGES = {'activity': '번역', 'audio': '오디오 추출', 'speech': '음성 인식', 'review': '의심 구간 재확인', 'write': '자막 쓰기',
          'translate': '번역', **TRANSLATE_PHASES}
# 마무리 검수에 드는 세부 단계 키
RECOVERY_NOTES = ('recovery',)
FINISH_KEYS = ('repair', 'audit', 'audit_think', 'verify')
# 번역 뒤 AI 용어 검토: 'term_review'(검토) → 'term_apply'(제안 적용: 그 용어가 든 줄만 다시 번역)
TERM_REVIEW = Stage('term_review', 'AI 용어 검토', 0.12, also=('term_apply',))


def _pre_review(on, weight=0.08, per_item=False):
    return Stage('pre_review', '번역 전 용어 검토', weight, per_item=per_item) if on else None


def _reference(on, weight=0.06, per_item=False):
    return Stage('reference', '이전 회차 읽기', weight, per_item=per_item) if on else None


def document_plan(*, reference=False, pre_review=False, auto_review=False):
    """문서 하나 번역: (이전 회차 읽기) → (번역 전 용어 검토) → 구간 번역 → 마무리 검수 → (AI 용어 검토)."""
    return StagePlan([_reference(reference), _pre_review(pre_review),
                      Stage('translate', '구간 번역', 0.74, notes=RECOVERY_NOTES),
                      Stage('finish', '마무리 검수', 0.06, also=FINISH_KEYS),
                      TERM_REVIEW if auto_review else None])


def folder_plan(*, media=False, auto_review=False):
    """폴더 번역: (영상·음성 자막 만들기) → 폴더 준비 → 파일 번역 → (AI 용어 검토).

    파일마다의 용어 검토·마무리 검수는 '파일 번역' 단계 안의 세부 설명으로 보인다(전체 진행률은
    서비스가 폴더 전체 분량으로 알린다)."""
    return StagePlan([Stage('media', '영상·음성 자막 만들기', 0.3) if media else None,
                      Stage('prepare', '폴더 요약·용어 준비', 0.06, also=('reference', 'pre_review')),
                      Stage('translate', '파일 번역', 0.8, notes=RECOVERY_NOTES + FINISH_KEYS),
                      TERM_REVIEW if auto_review else None])


def subtitle_plan(*, translate=False, reference=False, pre_review=False, auto_review=False, item='파일'):
    """영상·음성 → 자막(→ 번역).

    여러 파일이면 오디오 추출·인식·재확인은 모든 파일을 한꺼번에 하고(서비스의 warm), 자막 쓰기부터
    파일마다 되풀이한다. 파일 하나도 같은 목록으로 같은 순서를 거친다."""
    if not translate:
        return StagePlan([Stage('audio', STAGES['audio'], 0.06), Stage('speech', STAGES['speech'], 0.72),
                          Stage('review', STAGES['review'], 0.18),
                          Stage('write', STAGES['write'], 0.04, per_item=True)], item=item)
    return StagePlan([Stage('audio', STAGES['audio'], 0.04), Stage('speech', STAGES['speech'], 0.46),
                      Stage('review', STAGES['review'], 0.12),
                      Stage('write', STAGES['write'], 0.02, per_item=True),
                      _reference(reference, 0.03, per_item=True),
                      _pre_review(pre_review, 0.03, per_item=True),
                      Stage('translate', STAGES['translate'], 0.3, notes=RECOVERY_NOTES, per_item=True),
                      Stage('finish', '마무리 검수', 0.03, also=FINISH_KEYS, per_item=True),
                      TERM_REVIEW if auto_review else None], item=item)


def review_plan(*, sync=True, translate=False, reference=False, pre_review=False, auto_review=False):
    """기존 자막 검수: (싱크용 오디오 추출·인식) → 파일마다 검수(→ 번역) → (AI 용어 검토)."""
    return StagePlan([Stage('audio', STAGES['audio'], 0.05) if sync else None,
                      Stage('speech', STAGES['speech'], 0.35) if sync else None,
                      Stage('review', '자막 검수', 0.1, also=('write',), per_item=True),
                      _reference(translate and reference, 0.03, per_item=True),
                      _pre_review(translate and pre_review, 0.03, per_item=True),
                      Stage('translate', STAGES['translate'], 0.4, notes=RECOVERY_NOTES, per_item=True) if translate else None,
                      Stage('finish', '마무리 검수', 0.03, also=FINISH_KEYS, per_item=True) if translate else None,
                      TERM_REVIEW if translate and auto_review else None])


def model_plan(*, removes=0, installs=0):
    """모델 적용: Ollama 준비 → (삭제) → (모델마다 받기)."""
    return StagePlan([Stage('prepare', 'Ollama 준비', 0.04),
                      Stage('remove', '모델 삭제', 0.04) if removes else None,
                      Stage('install', '모델 받기', 0.92, per_item=True) if installs else None], item='모델')


def translation_activity(reason, size, attempt, waiting):
    labels = {'translate': '본문 번역', 'validation': '검증 실패', 'format': '응답 형식 오류',
              'limit': '생성 한도 도달', 'loop': '추론 반복 감지', 'timeout': '응답 지연',
              'budget': '복구 예산 소진', 'single': '한 줄씩 복구', 'summary': '문맥 요약'}
    if reason == 'audit_summary':
        names = {'number':'숫자', 'term':'용어', 'length':'길이', 'unchanged':'원문 동일', 'language':'언어 혼입', 'code':'식별자'}
        return f'검수 대상 {size}줄 · ' + ' · '.join(f'{names[k]} {v}줄' for k,v in waiting.items())
    if reason == 'audit_result':
        return (f"검수 해결 {size}줄 · 검토 필요 {waiting['review']}줄 · 원문 유지 {waiting['kept']}줄"
                f" · 저장 전 교정 대상 {waiting['codes']}줄 · 마무리 추론 감지 {waiting['reasoning']}회"
                f" (미요청 {waiting['unexpected']}회, 조기 중단 {waiting['stopped']}회)")
    label = labels.get(reason, reason)
    if attempt:
        return f'보류 구간 복구 · {label} · {size}줄 · 묶음 요청 {attempt}회차 · 남은 {waiting}줄'
    if reason == 'summary':
        return label
    action = '' if reason == 'translate' else ' 보류'
    return f'{label} · {size}줄{action} · 전체 보류 {waiting}줄'
