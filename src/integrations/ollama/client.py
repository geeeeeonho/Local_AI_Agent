"""Bounded loopback-only Ollama API transport; no environment proxies/redirects."""
from __future__ import annotations
import http.client
import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

_MAX_JSON = 4 * 1024 * 1024
_MAX_LINE = 128 * 1024
# chat 응답 마지막 줄의 실측값(나노초·토큰 수). 모델 평가가 속도·처리량을 잴 때 쓴다.
_STATS = ('total_duration', 'load_duration', 'prompt_eval_count', 'prompt_eval_duration',
          'eval_count', 'eval_duration')


class PullCancelled(RuntimeError):
    """A model download stopped on request (window closing / cancel)."""


class ModelServerError(RuntimeError):
    """The model server failed while answering, not the request itself.

    A runner that crashed mid-answer (HTTP 5xx, or an {"error": ...} line in
    the stream), a busy queue (503) and a stream cut off halfway usually go
    away on the next request, which reloads the model, so a caller may retry
    these where it would not retry a refused request (4xx). It stays a
    RuntimeError so Ollama's own words still reach the user.
    """


class OutputLimitError(ValueError):
    """The answer ran into num_predict: usually a repetition loop or endless
    reasoning. Asking the same thing again tends to run to the limit again.
    ``partial`` keeps the answer text received so far (never the reasoning)."""
    partial = ''


class ReasoningLoopError(OutputLimitError):
    """The reasoning stream is cycling before any answer has arrived."""


def _reasoning_loop(tail):
    # Only reasoning, never dialogue. Repetition must be consecutive, long,
    # and non-trivial. Keep numbers distinct (e.g. enumerating similar rows).
    tail = ' '.join(tail.casefold().split())
    return any(tail.endswith(tail[-n:] * 3) and len(set(tail[-n:])) >= 12
               for n in range(80, min(512, len(tail)//3)+1))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError('Ollama API redirect refused')


def model_name(value: str) -> str:
    if (not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,254}', value)
            or any(part in ('', '.', '..') for part in value.split('/'))):
        raise ValueError('invalid Ollama model name')
    return value


# The rule lives in core.models.registry so there is one of it. The local
# daemon attaches the user's credentials and proxies these to Ollama's servers,
# so the prompt leaves the machine through the daemon - not through anything
# this project prepared - and every OpenAI-compatible client, this one
# included, talks to them exactly like a local model.
from core.models.registry import is_cloud_tag  # noqa: E402  (re-export)


def local_model_name(value: str) -> str:
    """Model name for anything that must stay on this machine.

    Block promises no public egress and WARP/Tor promise a specific route. A
    cloud tag silently voids all three, so it is refused here rather than
    somewhere the network policy can no longer see it.
    """
    name = model_name(value)
    if is_cloud_tag(name):
        raise ValueError(
            'refusing the Ollama cloud model ' + name + ': it runs on Ollama\'s '
            'servers, so it would leave this machine outside the selected '
            'network policy. Choose a local tag.')
    return name


class OllamaClient:
    def __init__(self, base_url='http://127.0.0.1:11434', *, opener=None, timeout=10):
        parsed = urlsplit(base_url)
        if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or
                parsed.username or parsed.password or parsed.path or parsed.query or
                parsed.fragment or parsed.port is None):
            raise ValueError('use a literal IPv4 loopback HTTP endpoint with an explicit port')
        self.base_url, self.port, self.timeout = base_url, parsed.port, timeout
        self._no_think = set()
        self._no_disable = set()
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _request(self, path, payload=None, method=None):
        data = json.dumps(payload, allow_nan=False).encode('utf-8') if payload is not None else None
        return urllib.request.Request(self.base_url + path, data=data, method=method,
                                      headers={'Content-Type': 'application/json', 'Accept': 'application/json'})

    def _failure(self, error):
        """Ollama's own words for a failure, not just its status code.

        A refused pull or delete answers with {"error": "..."} and a non-2xx
        status, and urllib raises before the caller can read it. Reporting
        "HTTP Error 500" hid the part the user can act on - the tag that does
        not exist, the disk that is full, the registry that is unreachable.
        """
        detail = ''
        try:
            body = error.read(_MAX_JSON + 1)
            value = json.loads(body.decode('utf-8', 'replace'))
            if isinstance(value, dict) and value.get('error'):
                detail = str(value['error'])
        except Exception:
            detail = ''
        finally:
            try:
                error.close()
            except Exception:
                pass
        failure = RuntimeError(detail or 'Ollama refused the request (HTTP %s)' % (error.code,))
        failure.status = error.code
        return failure

    def _open(self, request, timeout):
        try:
            return self.opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            raise self._failure(error) from None

    def _json(self, path, payload=None, method=None, *, empty=False):
        with self._open(self._request(path, payload, method), self.timeout) as response:
            raw = response.read(_MAX_JSON + 1)
        if len(raw) > _MAX_JSON:
            raise RuntimeError('Ollama JSON response exceeds size limit')
        if not raw and empty:
            return {}
        value = json.loads(raw.decode('utf-8'))
        if not isinstance(value, dict):
            raise ValueError('Ollama response must be an object')
        if value.get('error'):
            raise RuntimeError(str(value['error']))
        return value

    def list_models(self) -> list[dict]:
        models = self._json('/api/tags').get('models')
        if not isinstance(models, list) or not all(isinstance(m, dict) and isinstance(m.get('name'), str) for m in models):
            raise ValueError('Ollama tags response has no valid models array')
        return models

    def loaded_models(self) -> list[dict]:
        """Currently loaded models, not installed tags (Ollama /api/ps).

        VRAM 'free' is misleading while an older model is still loaded. Callers
        may auto-prefer a GPU-fitting model only when the daemon is idle.
        """
        models = self._json('/api/ps').get('models')
        if not isinstance(models, list) or not all(isinstance(m, dict) for m in models):
            raise ValueError('Ollama running-model response has no valid models array')
        return models

    def version(self) -> str:
        """Ollama 엔진 버전(/api/version). 평가 보고서에 남긴다."""
        return str(self._json('/api/version').get('version') or '')

    def show(self, name: str) -> dict:
        return self._json('/api/show', {'model': model_name(name)})

    def remove(self, name: str):
        self._json('/api/delete', {'model': model_name(name)}, 'DELETE', empty=True)

    def can_think(self, name):
        model = local_model_name(name)
        return model not in self._no_think and model not in self._no_disable

    def chat(self, name: str, messages: list[dict], *, temperature: float = 0.2,
             format=None, think=False, num_ctx=None, num_predict=None, cancelled=None,
             keep_alive=None, stats=None, seed=None) -> str:
        """로컬 모델에 요청하고 답변 문자열을 돌려준다.

        스트리밍으로 받으므로 소켓 제한 시간은 "전체 생성 시간"이 아니라 "토큰 사이 대기"에만
        적용된다. 느린 CPU·대형 모델도 생성이 이어지는 한 끊기지 않으며, 토큰 사이마다 취소를
        확인한다. ``think=False``는 추론 모델의 <think> 출력을 끈다. 이 옵션이나 ``format``을
        모르는 구버전 Ollama가 거부하면 추론을 먼저 끄고, 끄기도 거부할 때만 추론 옵션을 뺀다.
        ``stats``(dict)를 주면 첫 글자까지 걸린 초(ttft_s)와 Ollama가 마지막 줄에 알려 준 시간·토큰 수
        (total_duration, load_duration, prompt_eval_count/duration, eval_count/duration, 나노초)를 채운다.
        ``seed``를 주면 샘플링을 고정한다(같은 입력·설정이면 같은 답: 모델 비교 실험용).
        """
        options = {'temperature': float(temperature)}
        if seed is not None:
            options['seed'] = int(seed)
        if num_ctx:
            options['num_ctx'] = int(num_ctx)
        if num_predict:
            options['num_predict'] = int(num_predict)
        payload = {'model': local_model_name(name), 'messages': messages,
                   'stream': True, 'options': options}
        if keep_alive:
            payload['keep_alive'] = keep_alive
        if format is not None and not getattr(self, '_no_format', False):
            payload['format'] = format
        model = payload['model']
        if think is not None and model not in self._no_disable:
            payload['think'] = bool(think) and model not in self._no_think
        # Every rejection removes an option or downgrades True to False.
        # Omitting think can enable a model's default reasoning.
        while True:
            try:
                return self._chat_stream(payload, cancelled, stats)
            except ModelServerError:
                raise
            except RuntimeError as exc:
                detail = str(exc).lower()
                if 'think' in payload and 'think' in detail:
                    if payload['think']:
                        self._no_think.add(model)
                        payload['think'] = False
                    else:
                        self._no_disable.add(model)
                        payload.pop('think')
                elif 'format' in payload and ('format' in detail or 'schema' in detail):
                    self._no_format = True
                    payload.pop('format')
                else:
                    raise

    def _chat_stream(self, payload, cancelled, stats=None):
        self._aborted = False
        parts, size, reason = [], 0, ''
        started_output = False
        tails = {'thinking': '', 'content': ''}
        checked = dict.fromkeys(tails, 0)
        if hasattr(stats, 'begin_http'):
            stats.begin_http()
            stats['think_enabled'] = bool(payload.get('think'))
        started = time.monotonic()
        remaining = getattr(stats, 'read_timeout', None)
        timeout = min(self.timeout, remaining()) if remaining else self.timeout
        try:
            with self._open(self._request('/api/chat', payload), timeout) as response:
                self._active = response
                sock = getattr(getattr(getattr(response,'fp',None),'raw',None),'_sock',None)
                while True:
                    if cancelled is not None and cancelled():
                        raise InterruptedError('Translation cancelled')
                    if remaining:
                        wait = min(self.timeout, remaining())
                        if sock is not None:
                            sock.settimeout(wait)
                    raw = response.readline(_MAX_LINE + 1)
                    if remaining:
                        remaining()
                    if not raw:
                        raise ModelServerError('Incomplete chat stream: missing done signal')
                    if len(raw) > _MAX_LINE:
                        raise RuntimeError('Ollama chat line exceeds size limit')
                    if not raw.strip():
                        continue
                    message = json.loads(raw.decode('utf-8'))
                    if not isinstance(message, dict):
                        raise ValueError('Ollama chat chunk must be an object')
                    if message.get('error'):
                        detail = str(message['error'])
                        # Some older servers reject an option in the first JSON line
                        # instead of an HTTP 400. Only retry explicit option errors.
                        if not started_output and re.search(
                                r'does not support|unsupported|unknown (?:field|option)|not supported',
                                detail, re.I) and re.search(r'think|format|schema', detail, re.I):
                            raise RuntimeError(detail)
                        raise ModelServerError(detail)
                    body = message.get('message')
                    content = body.get('content') if isinstance(body, dict) else None
                    if isinstance(body, dict):
                        for channel in tails:
                            chunk = body.get(channel)
                            if not isinstance(chunk, str) or not chunk:
                                continue
                            started_output = True
                            if stats is not None:
                                key = 'thinking_chars' if channel == 'thinking' else 'answer_chars'
                                stats[key] = stats.get(key, 0) + len(chunk)
                                stats['phase'] = channel
                            # Bound memory and check only sustained, exact multi-sentence loops.
                            if hasattr(stats, 'begin_http'):
                                if stats.observe(channel, payload['options'].get('num_predict')):
                                    raise OutputLimitError('Generation time budget exceeded')
                                tails[channel] = (tails[channel] + chunk)[-4096:]
                                checked[channel] += len(chunk)
                                if checked[channel] >= (128 if channel=='thinking' else 256):
                                    checked[channel] = 0
                                    tail = tails[channel]
                                    if channel=='thinking' and not parts and _reasoning_loop(tail):
                                        raise ReasoningLoopError('Repeated reasoning loop')
                                    if any(tail.endswith(tail[-n:] * 8) and len(set(tail[-n:])) >= 10
                                           for n in range(96, len(tail)//8 + 1)):
                                        raise OutputLimitError('Repeated generation loop')
                    if isinstance(content, str) and content:
                        if stats is not None and not parts:
                            stats['ttft_s'] = time.monotonic() - started
                        parts.append(content)
                        size += len(content)
                        if size > _MAX_JSON:
                            raise RuntimeError('Ollama chat response exceeds size limit')
                    if message.get('done'):
                        reason = str(message.get('done_reason') or '')
                        if stats is not None:
                            stats.update((key, message[key]) for key in _STATS if isinstance(message.get(key), int))
                        break
        except InterruptedError:
            raise
        except Exception as exc:
            if self._aborted:
                raise InterruptedError('Translation cancelled') from None
            if isinstance(exc, OutputLimitError):
                exc.partial = ''.join(parts)
            if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError):
                raise exc.reason from exc
            if isinstance(exc, http.client.HTTPException) or getattr(exc, 'status', 0) >= 500:
                raise ModelServerError(str(exc) or type(exc).__name__) from exc
            raise
        finally:
            self._active = None
        if self._aborted:
            raise InterruptedError('Translation cancelled')
        if reason == 'length':
            cut = OutputLimitError('Model output hit the length limit')
            cut.partial = ''.join(parts)
            raise cut
        return ''.join(parts)

    def abort(self):
        """다른 스레드에서 진행 중인 chat 응답을 즉시 끊는다(최선 노력)."""
        self._aborted = True
        response = getattr(self, '_active', None)
        if response is None:
            return
        try:
            import socket
            sock = response.fp.raw._sock  # http.client 응답의 실제 소켓
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            response.close()
        except Exception:
            pass

    def pull(self, name: str, progress=None, cancel=None):
        """Stream one download. ``cancel`` (a threading.Event) stops it between
        progress lines: closing the connection makes Ollama stop the download
        and keep the partial blobs, so the next pull resumes instead of waiting
        for gigabytes to finish before the window may close."""
        request = self._request('/api/pull', {'model': model_name(name), 'stream': True})
        success = False
        with self._open(request, max(self.timeout, 120)) as response:
            while True:
                if cancel is not None and cancel.is_set():
                    raise PullCancelled('모델 다운로드를 중단했습니다: ' + model_name(name))
                raw = response.readline(_MAX_LINE + 1)
                if not raw:
                    break
                if len(raw) > _MAX_LINE:
                    raise RuntimeError('Ollama progress line exceeds size limit')
                message = json.loads(raw.decode('utf-8'))
                if not isinstance(message, dict):
                    raise ValueError('Ollama progress must be an object')
                if message.get('error'):
                    raise RuntimeError(str(message['error']))
                if progress:
                    progress(message)
                success = message.get('status') == 'success'
                if success:
                    break
        if not success:
            raise RuntimeError('Ollama pull ended before terminal success')
