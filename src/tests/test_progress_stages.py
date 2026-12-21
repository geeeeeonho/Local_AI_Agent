"""여러 단계 작업의 전체 진행률(core.progress)과 작업별 단계 목록(apps.shared.job_stages)."""
import threading

import pytest

from core.progress import Snapshot, Stage, StagePlan, StageTracker


def plan():
    return StagePlan([Stage('pre', '번역 전 용어 검토', 1), Stage('translate', '구간 번역', 6),
                      Stage('finish', '마무리 검수', 1, also=('audit', 'verify')), Stage('terms', 'AI 용어 검토', 2)])


def test_snapshot_reads_as_step_number_name_and_overall_percent():
    steps = StageTracker(plan())
    assert steps.snapshot().text() == '1/4 단계 · 번역 전 용어 검토 · 전체 0%'
    snap = steps.report('translate', 0.5, '60/120 구간')
    assert snap.headline() == '2/4 단계 · 구간 번역'
    assert snap.percent == 40                       # 앞 단계 1/10 + 구간 번역 6/10의 절반
    assert snap.text() == '2/4 단계 · 구간 번역 · 전체 40% · 60/120 구간'


def test_sub_steps_count_toward_their_stage_and_repeat_names_are_trimmed():
    steps = StageTracker(plan())
    snap = steps.report('audit', 0.5, '마무리 검수 · 문제 줄 다시 번역 2/4')
    assert snap.headline() == '3/4 단계 · 마무리 검수'
    assert snap.percent == 75
    assert snap.detail_text() == '문제 줄 다시 번역 2/4'


def test_stages_only_move_forward_and_overall_never_drops():
    steps = StageTracker(plan())
    steps.report('translate', 0.9)
    later = steps.report('finish', 0.0)
    back = steps.report('translate', 0.1, '늦게 온 보고')       # 지난 단계 보고: 설명만 바뀐다
    assert back.number == later.number == 3
    assert back.detail == '늦게 온 보고'
    assert steps.report('verify', 0.0).overall >= later.overall
    unknown = steps.report('who-knows', 0.5, '모르는 키')
    assert unknown.number == 3 and unknown.detail == '모르는 키'


def test_optional_stages_drop_out_and_number_the_rest():
    short = StagePlan([None, Stage('translate', '구간 번역'), None])
    assert StageTracker(short).report('translate', 1.0).text() == '1/1 단계 · 구간 번역 · 전체 100%'
    with pytest.raises(ValueError):
        StagePlan([None])


def test_notes_change_only_the_description():
    steps = StageTracker(StagePlan([Stage('translate', '파일 번역', notes=('audit',)), Stage('terms', '검토')]))
    steps.report('translate', 0.4)
    snap = steps.report('audit', 0.9, '문제 줄 다시 번역')
    assert snap.number == 1 and snap.percent == 20 and snap.detail == '문제 줄 다시 번역'


def test_per_item_stages_repeat_for_each_file_inside_one_overall_bar():
    batch = StagePlan([Stage('speech', '음성 인식', 4), Stage('write', '자막 쓰기', 1, per_item=True),
                       Stage('translate', '번역', 4, per_item=True), Stage('terms', '용어 검토', 1)])
    steps = StageTracker(batch)
    assert steps.report('speech', 1.0).percent == 40
    steps.item(1, 2, 'a.mp4')
    first = steps.report('translate', 1.0)
    assert first.headline() == '파일 1/2 · 3/4 단계 · 번역' and first.percent == 65
    second = steps.item(2, 2, 'b.mp4')
    assert second.headline() == '파일 2/2 · 2/4 단계 · 자막 쓰기'      # 다음 파일은 되풀이 단계 처음부터
    assert second.percent == 65 and second.detail == 'b.mp4'
    assert steps.report('speech', 0.0).number == 2                   # 묶음 처리 뒤 파일마다 오는 보고
    assert steps.report('translate', 0.5).percent == 80
    done = steps.finish()
    assert done.percent == 100 and done.headline() == '파일 2/2 · 4/4 단계 · 용어 검토'


def test_per_item_stages_must_be_together():
    with pytest.raises(ValueError):
        StagePlan([Stage('a', 'A', per_item=True), Stage('b', 'B'), Stage('c', 'C', per_item=True)])


def test_snapshot_travels_through_events_as_plain_values():
    from core.events import EventBus
    seen = []
    bus = EventBus()
    bus.subscribe('runtime.progress', seen.append)
    snap = StageTracker(plan()).report('translate', 0.25, '30/120')
    bus.emit('runtime.progress', {'steps': snap.as_dict()})
    again = Snapshot.of(seen[0].payload['steps'])
    assert again.text() == snap.text()
    assert Snapshot.of(None) is None and Snapshot.of({'label': 'x'}) is None


def test_tracker_is_safe_to_feed_from_several_threads():
    steps = StageTracker(plan())
    def feed():
        for n in range(200):
            steps.report('translate', n / 200)
    threads = [threading.Thread(target=feed) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert steps.snapshot().number == 2


def test_job_plans_follow_the_options_the_user_picked():
    from apps.shared import job_stages as jobs
    labels = lambda p: [stage.label for stage in p.stages]
    assert labels(jobs.document_plan()) == ['구간 번역', '마무리 검수']
    assert labels(jobs.document_plan(pre_review=True, auto_review=True)) == [
        '번역 전 용어 검토', '구간 번역', '마무리 검수', 'AI 용어 검토']
    assert labels(jobs.folder_plan(media=True, auto_review=True))[0] == '영상·음성 자막 만들기'
    assert len(jobs.subtitle_plan()) == 4 and len(jobs.subtitle_plan(translate=True, auto_review=True)) == 7
    assert labels(jobs.model_plan(installs=2)) == ['Ollama 준비', '모델 받기']
    assert len(jobs.review_plan(sync=False)) == 1
    # 문서 번역: 마무리 세부 단계(서비스의 PHASES)는 모두 '마무리 검수'로 모인다
    from services.tools.translation import PHASES
    doc = jobs.document_plan(pre_review=True)
    assert doc.index('recovery') == doc.index('translate')
    finish = set(PHASES) - {'pre_review', 'prepare', 'recovery'}
    assert {doc.stages[doc.index(key)].label for key in finish} == {'마무리 검수'}
    folder = jobs.folder_plan()
    assert all(folder.index(key) is not None for key in PHASES)


def test_recovery_does_not_skip_remaining_translation_progress():
    from core.progress import StageTracker
    from apps.shared import job_stages as plans
    for plan in [plans.document_plan(), plans.folder_plan(), plans.subtitle_plan(translate=True),
                 plans.review_plan(translate=True)]:
        steps = StageTracker(plan)
        before = steps.report('translate', 0.5)
        resuming = steps.report('recovery', 0.0, '보류 구간 복구')
        assert resuming.overall == before.overall
        assert steps.report('translate', 0.6).overall > resuming.overall
