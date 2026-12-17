"""Progress reporting helpers shared by services and screens.

``LogAdapter`` adapts one progress callback to the logger protocol services
expect. ``StagePlan``/``StageTracker`` turn the per-step callbacks of a long,
multi-step job into one "2/4 단계 · 구간 번역 · 전체 41%" picture.

Long waits in this product are reported two different ways. Runtimes take a
single ``log(message)`` callable; the Docker and Ollama services take an object
with ``info``/``ok``/``warn``/``error``. Where those meet, the logger argument
was simply left out, and a ninety-second Docker Desktop boot or a thirty-second
Ollama start ran with nothing on screen at all.
"""


class LogAdapter:
    """Wrap a ``log(message)`` callable as an info/ok/warn/error logger."""

    __slots__ = ('_log',)

    def __init__(self, log):
        self._log = log if callable(log) else (lambda message: None)

    def _say(self, prefix, message):
        try:
            self._log(prefix + str(message))
        except Exception:
            pass

    def info(self, message):
        self._say('', message)

    def ok(self, message):
        self._say('', message)

    def warn(self, message):
        self._say('주의: ', message)

    def error(self, message):
        self._say('오류: ', message)



# ── 여러 단계로 된 긴 작업의 전체 진행률 ─────────────────────────────────
#
# 번역은 '번역 전 용어 검토 → 구간 번역 → 마무리 검수 → AI 용어 검토'처럼 여러 단계를 거친다.
# 단계마다 서비스가 따로 0~100%를 알려 와서, 막대가 단계마다 처음부터 다시 차거나 100%에서 한참
# 멈춘 것처럼 보였고 지금 몇 번째 단계인지 알 수 없었다. 여기서는 작업을 시작할 때 단계 목록
# (StagePlan)을 정하고, 단계 보고를 StageTracker에 넣으면 '몇 번째 단계 · 단계 이름 · 전체 %'를
# 돌려준다. 화면 코드는 단계 이름과 비중만 정하고 계산은 모두 여기서 한다.


class Stage:
    """작업의 한 단계.

    key: 서비스가 보고하는 단계 키. also: 같은 단계로 볼 다른 키(세부 단계, 그 진행률도 단계 진행률로 쓴다).
    notes: 이 단계 안에서 설명만 바꾸는 키(자기 진행률이 단계 진행률과 다른 세부 작업).
    weight: 전체 진행률에서 차지하는 몫(상대값). per_item: 파일·모델마다 되풀이되는 단계
    (되풀이 단계들은 목록에서 붙어 있어야 한다)."""

    __slots__ = ('key', 'label', 'weight', 'also', 'notes', 'per_item')

    def __init__(self, key, label, weight=1.0, *, also=(), notes=(), per_item=False):
        if weight < 0:
            raise ValueError('stage weight must not be negative')
        self.key, self.label, self.weight = str(key), str(label), float(weight)
        self.also, self.notes, self.per_item = tuple(also), tuple(notes), bool(per_item)

    def __repr__(self):
        return 'Stage(%r, %r, %r)' % (self.key, self.label, self.weight)


def _clamp(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if value != value else max(0.0, min(1.0, value))


class StagePlan:
    """한 작업의 단계 목록. None 항목은 빠진다(선택에 따라 단계를 넣고 뺄 때 편하게).

    item: 되풀이 단계의 대상 이름('파일'·'모델'). 화면에 '파일 2/5'처럼 보인다."""

    def __init__(self, stages, *, item='파일'):
        self.stages = tuple(stage for stage in stages if stage is not None)
        if not self.stages:
            raise ValueError('a plan needs at least one stage')
        self.item = item
        self._index = {}
        for number, stage in enumerate(self.stages):
            for key in (stage.key,) + stage.also + stage.notes:
                self._index.setdefault(key, number)
        group = [number for number, stage in enumerate(self.stages) if stage.per_item]
        if group and group != list(range(group[0], group[-1] + 1)):
            raise ValueError('per-item stages must be next to each other')
        self._group = (group[0], group[-1]) if group else None
        total = sum(stage.weight for stage in self.stages)
        self._weights = tuple((stage.weight / total) if total else 1.0 / len(self.stages)
                              for stage in self.stages)

    def __len__(self):
        return len(self.stages)

    def index(self, key):
        """단계 키(또는 세부 단계 키) → 목록 위치. 모르는 키면 None."""
        return self._index.get(key)

    def overall(self, index, fraction, item=(1, 1)):
        """index 단계가 fraction만큼 됐을 때 전체 진행률(0~1). item=(몇 번째, 모두)."""
        fraction = _clamp(fraction)
        position, count = item
        count = max(1, int(count))
        position = max(1, min(count, int(position)))
        group = self._group
        inside = group is not None and group[0] <= index <= group[1]
        value = 0.0
        for number, weight in enumerate(self._weights):
            if number < index:
                done = 1.0
            elif number == index:
                done = fraction
            else:
                done = 0.0
            if group is not None and group[0] <= number <= group[1]:
                if inside:              # 되풀이 단계: 앞 대상은 다 끝났고 지금 대상은 이만큼
                    done = (position - 1 + done) / count
                elif index < group[0]:
                    done = 0.0
            value += weight * done
        return _clamp(value)


class Snapshot:
    """한 시점의 진행 상황. 이벤트로 화면 스레드에 넘길 수 있게 as_dict/of를 둔다."""

    __slots__ = ('number', 'count', 'label', 'overall', 'detail', 'item', 'items', 'noun')

    def __init__(self, number, count, label, overall, detail='', item=0, items=0, noun='파일'):
        self.number, self.count, self.label = int(number), int(count), str(label)
        self.overall, self.detail = _clamp(overall), str(detail or '')
        self.item, self.items, self.noun = int(item or 0), int(items or 0), str(noun or '')

    @property
    def percent(self):
        return int(self.overall * 100 + 1e-9)

    def headline(self):
        """'파일 2/5 · 2/4 단계 · 구간 번역' (대상이 하나면 앞부분은 없다)."""
        lead = ('%s %d/%d · ' % (self.noun, self.item, self.items)) if self.items > 1 else ''
        return '%s%d/%d 단계 · %s' % (lead, self.number, self.count, self.label)

    def detail_text(self):
        """세부 설명. 단계 이름으로 시작하면 겹치는 앞부분을 뺀다('마무리 검수 · 문제 줄…' → '문제 줄…')."""
        detail = self.detail
        for prefix in (self.label + ' · ', self.label):
            if detail.startswith(prefix):
                detail = detail[len(prefix):].strip()
                break
        return detail

    def text(self):
        """'2/4 단계 · 구간 번역 · 전체 41% · 45/120' 한 줄."""
        parts = [self.headline(), '전체 %d%%' % self.percent, self.detail_text()]
        return ' · '.join(part for part in parts if part)

    def as_dict(self):
        return {'number': self.number, 'count': self.count, 'label': self.label, 'overall': self.overall,
                'detail': self.detail, 'item': self.item, 'items': self.items, 'noun': self.noun}

    @classmethod
    def of(cls, data):
        """as_dict()로 만든 값 → Snapshot. 값이 아니면 None."""
        if isinstance(data, cls):
            return data
        try:
            return cls(data['number'], data['count'], data['label'], data['overall'], data.get('detail', ''),
                       data.get('item', 0), data.get('items', 0), data.get('noun', '파일'))
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    def __repr__(self):
        return 'Snapshot(%r)' % self.text()


class StageTracker:
    """단계 보고를 받아 Snapshot을 만든다. 여러 스레드에서 불러도 된다.

    - 단계는 앞으로만 간다: 이미 지난 단계의 보고(묶음 처리 뒤 파일마다 다시 오는 '오디오 추출' 같은
      보고)는 지금 단계의 설명만 바꾼다. 다음 대상(item)으로 넘어가면 되풀이 단계의 처음부터 다시 간다.
    - 전체 진행률은 줄지 않는다(세부 단계마다 0부터 다시 세는 보고가 막대를 되돌리지 않게)."""

    def __init__(self, plan):
        import threading
        self.plan = plan
        self._lock = threading.Lock()
        self._index = 0
        self._fraction = 0.0
        self._detail = ''
        self._item = (1, 1)
        self._best = 0.0
        self._finished = False

    def _snapshot(self):
        value = 1.0 if self._finished else self.plan.overall(self._index, self._fraction, self._item)
        self._best = max(self._best, value)
        stage = self.plan.stages[self._index]
        item, items = self._item if self._item[1] > 1 else (0, 0)
        return Snapshot(self._index + 1, len(self.plan), stage.label, self._best, self._detail,
                        item, items, self.plan.item)

    def snapshot(self):
        with self._lock:
            return self._snapshot()

    def report(self, key, fraction=None, detail=''):
        """key 단계가 fraction(0~1, None이면 그대로)만큼 됐다. 모르는 키는 지금 단계의 설명만 바꾼다."""
        with self._lock:
            index = self.plan.index(key)
            if index is not None and index > self._index:
                self._index, self._fraction = index, 0.0
            if (index is not None and index == self._index and fraction is not None
                    and key not in self.plan.stages[index].notes):
                self._fraction = _clamp(fraction)
            self._detail = str(detail or '')
            return self._snapshot()

    def item(self, position, count, detail=''):
        """되풀이 단계의 position번째(1부터) 대상을 시작한다. 되풀이 단계 전이면 자리만 기억한다."""
        with self._lock:
            count = max(1, int(count))
            item = (max(1, min(count, int(position))), count)
            group = self.plan._group
            if group is not None and self._index >= group[0] and item != self._item:
                self._index, self._fraction = group[0], 0.0
            if item != self._item or detail:
                self._detail = str(detail or '')
            self._item = item
            return self._snapshot()

    def finish(self, detail=''):
        """다 끝났다: 마지막 단계 · 전체 100%."""
        with self._lock:
            self._index, self._fraction, self._finished = len(self.plan) - 1, 1.0, True
            if self._item[1] > 1:
                self._item = (self._item[1], self._item[1])
            self._detail = str(detail or '')
            return self._snapshot()


__all__ = ['LogAdapter', 'Stage', 'StagePlan', 'Snapshot', 'StageTracker']
