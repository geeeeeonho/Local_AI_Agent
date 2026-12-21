"""Job-local counters. Never retain prompts, model text or glossary entries."""
from collections import Counter, defaultdict
from time import monotonic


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
        self.metrics.charge(self.indexes)
        self.metrics.stages[self.stage]['http_requests'] += 1

    def observe(self, channel, predict):
        now = monotonic()
        if self.first_chunk is None:
            self.first_chunk = self.last_tick = now
        if self.metrics.on_progress and now - self.last_tick >= 2:
            elapsed = now - self.started
            chars = self.get('thinking_chars',0) + self.get('answer_chars',0)
            self.metrics.on_progress(channel, elapsed, chars / max(.001,now-self.first_chunk),
                                     sum(s['http_requests'] for s in self.metrics.stages.values()))
            self.last_tick = now
        # Keep cold-load time out of the generation deadline. Use a generous
        # margin and only apply after observing the same stage on this job.
        return (self.seconds_per_token and predict and
                now-self.first_chunk > max(180, 4 * predict * self.seconds_per_token))

    def finish(self, error=None):
        row = self.metrics.stages[self.stage]
        row['attempts'] += 1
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
        self.max_per_unit = 10

    def charge(self, indexes):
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
