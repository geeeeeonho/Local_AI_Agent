"""Job-local counters. Never retain prompts, model text or glossary entries."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from time import monotonic


# Wall-clock backstops. The ordinary path reacts to validation and stream
# signals without waiting for these ceilings.
SUMMARY_SECONDS = 45
FIRST_TOKEN_SECONDS = 90
COLD_LOAD_SECONDS = 180
GENERATION_SECONDS = 180
LONG_GENERATION_SECONDS = 360
MIN_GENERATION_SECONDS = 60
RECOVERY_MAX_SECONDS = 300
RECOVERY_SECONDS_PER_ROW = 12
HTTP_ATTEMPTS = 4
AUDIT_REASONING_SECONDS = 16
AUDIT_REASONING_CHARS = 3200
UNREQUESTED_SECONDS = 8
UNREQUESTED_CHARS = 1600


class RequestStats(dict):
    """Ollama invokes begin_http even for internal option fallbacks."""
    def __init__(self, metrics, stage, indexes):
        super().__init__()
        self.metrics = metrics
        self.stage = stage
        self.indexes = indexes
        self.started = monotonic()
        self.last_tick = self.started
        self.first_chunk = None
        counts = metrics.stages[stage]
        self.seconds_per_token = counts['eval_duration'] / (1e9 * max(1,counts['eval_count']))

    def begin_http(self):
        self.first_chunk = None
        self.http_started = monotonic()
        self.metrics.charge(self.indexes)
        self.metrics.stages[self.stage]['http_requests'] += 1

    def read_timeout(self):
        """Remaining wall time, including empty packets and slow first tokens."""
        now = monotonic()
        if self.stage == 'summary':
            limit = self.started + SUMMARY_SECONDS
        elif self.first_chunk is None:
            limit = self.http_started + (COLD_LOAD_SECONDS if self.stage == 'plan' else FIRST_TOKEN_SECONDS)
        else:
            limit = self.first_chunk + self.generation_limit
        if self.metrics.deadline is not None:
            limit = min(limit, self.metrics.deadline)
        if now >= limit:
            raise TimeoutError('Translation time budget exhausted')
        return limit - now

    def observe(self, channel, predict):
        now = monotonic()
        if self.first_chunk is None:
            self.first_chunk = self.last_tick = now
            ceiling = LONG_GENERATION_SECONDS if (predict or 0) > 6144 else GENERATION_SECONDS
            expected = (predict or 0) * self.seconds_per_token
            self.generation_limit = min(ceiling, max(MIN_GENERATION_SECONDS, expected*3)) if expected else ceiling
        if channel == 'thinking' and not self.get('answer_chars'):
            requested = self.get('think_enabled', False)
            if self.stage in ('audit', 'audit_think', 'repair', 'verify'):
                seconds = AUDIT_REASONING_SECONDS if requested else UNREQUESTED_SECONDS
                chars = AUDIT_REASONING_CHARS if requested else UNREQUESTED_CHARS
                if now-self.first_chunk >= seconds or self.get('thinking_chars',0) >= chars:
                    self['reasoning_stop'] = True
                    self.metrics.stages[self.stage]['reasoning_stops'] += 1
                    return True
        if self.metrics.on_progress and now - self.last_tick >= 2:
            elapsed = now - self.started
            chars = self.get('thinking_chars',0) + self.get('answer_chars',0)
            self.metrics.on_progress(channel, elapsed, chars / max(.001,now-self.first_chunk),
                                     sum(s['http_requests'] for s in self.metrics.stages.values()))
            self.last_tick = now
        return now-self.first_chunk >= self.generation_limit

    def finish(self, error=None):
        row = self.metrics.stages[self.stage]
        row['attempts'] += 1
        if self.get('thinking_chars'):
            row['reasoning_responses'] += 1
            if not self.get('think_enabled'):
                row['unexpected_reasoning'] += 1
        row['seconds'] += monotonic() - self.started
        if error:
            row[type(error).__name__] += 1
        for key in ('eval_count', 'prompt_eval_count', 'load_duration', 'eval_duration',
                    'prompt_eval_duration', 'thinking_chars', 'answer_chars'):
            if key in self:
                row[key] += self[key]


class BudgetExceeded(ValueError):
    pass


class TranslationMetrics:
    def __init__(self):
        self.stages = defaultdict(Counter)
        self.requests = Counter()
        self.on_progress = None
        self.stage = 'plan'
        self.remaining = None
        self.max_per_unit = 7
        self.skip_reasoning = 0
        self.deadline = None
        self.batch_limit = None
        self.batch_attempts = 0

    @contextmanager
    def batch(self, size, *, recovery=False, precise=False):
        # Reserve one fallback per row, but bound cumulative time even on a slow server.
        self.batch_limit = HTTP_ATTEMPTS + (size if recovery else 0)
        self.batch_attempts = 0
        if recovery:
            seconds = min(RECOVERY_MAX_SECONDS, FIRST_TOKEN_SECONDS + RECOVERY_SECONDS_PER_ROW*size)
        else:
            seconds = FIRST_TOKEN_SECONDS + (LONG_GENERATION_SECONDS if precise else GENERATION_SECONDS)
        self.deadline = monotonic() + seconds
        try:
            yield
        finally:
            self.deadline = self.batch_limit = None

    def check_batch(self):
        if self.batch_limit is not None and (
                self.batch_attempts >= self.batch_limit or monotonic() >= self.deadline):
            raise BudgetExceeded('Translation batch budget exhausted')

    def charge(self, indexes):
        self.check_batch()
        if self.batch_limit is not None:
            self.batch_attempts += 1
        if not indexes:
            return
        if self.remaining == 0 or any(self.requests[i] >= self.max_per_unit for i in indexes):
            raise BudgetExceeded('Translation request budget exhausted')
        if self.remaining is not None:
            self.remaining -= 1
        self.requests.update(indexes)

    def report(self):
        result = {}
        for stage, counts in self.stages.items():
            row = dict(counts)
            if counts['eval_duration']:
                row['tokens_per_second'] = round(counts['eval_count'] * 1e9 / counts['eval_duration'], 2)
            result[stage] = row
        return result
