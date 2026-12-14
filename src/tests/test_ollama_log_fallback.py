"""A log file must never be the reason Ollama does not start.

Seen on a real machine: ``C:\\LocalAI\\users\\<account>\\logs\\ollama_run.log``
refused this account (``[Errno 13] Permission denied``) while the folder
around it was fine, and every model install failed at "prepare Ollama".

The broker now serves every account on the PC, so its raw output is not
persisted at all (README: "원시 로그 미저장"). Starting it can therefore never
depend on a log file, and no file is created that could leak one account's
prompts to another.
"""
from launcher.services import ollama as module
from launcher.services.ollama import OllamaService


def service(tmp_path):
    said = []

    class Log:
        def info(self, m): said.append(str(m))
        def ok(self, m): said.append(str(m))
        def warn(self, m): said.append(str(m))
        def error(self, m): said.append(str(m))

    root = tmp_path / 'LocalAI'
    svc = OllamaService(root / 'environment', logger=Log(), model_dir=root / 'models',
                        state_dir=root / 'users' / 'Tester' / 'logs')
    svc.said = said
    return svc


def _capture_popen(monkeypatch):
    launched = {}

    class Process:
        pid = 4242

    def popen(command, **kwargs):
        launched['command'] = command
        launched.update(kwargs)
        return Process()

    monkeypatch.setattr(module.subprocess, 'Popen', popen)
    return launched


def test_the_broker_starts_with_its_output_discarded(tmp_path, monkeypatch):
    svc = service(tmp_path)
    launched = _capture_popen(monkeypatch)
    assert svc._launch() == 4242
    assert launched['stdout'] is module.subprocess.DEVNULL
    assert launched['stderr'] is module.subprocess.DEVNULL
    assert not svc.log_file.exists(), 'no raw broker log is written anywhere'


def test_a_refused_log_folder_cannot_stop_the_broker(tmp_path, monkeypatch):
    svc = service(tmp_path)
    # The private log folder is a file here, so nothing could be opened in it.
    svc.log_file.parent.parent.mkdir(parents=True)
    svc.log_file.parent.write_text('not a folder', encoding='utf-8')
    launched = _capture_popen(monkeypatch)
    assert svc._launch() == 4242
    assert launched['stdout'] is module.subprocess.DEVNULL


def test_a_refused_state_file_does_not_turn_a_running_server_into_a_failure(tmp_path, monkeypatch):
    svc = service(tmp_path)
    monkeypatch.setattr(svc, '_store_runtime_state',
                        lambda pid: (_ for _ in ()).throw(PermissionError(13, 'denied')))
    svc._write_runtime_state(4242)
    assert any('실행 기록을 저장하지 못했습니다' in line for line in svc.said)


def test_prompts_never_reach_the_shared_log(tmp_path):
    svc = service(tmp_path)
    env = svc.env_vars({'OLLAMA_DEBUG': '1', 'PATH': 'x'})
    assert 'OLLAMA_DEBUG' not in env


def test_the_broker_reserves_one_kv_cache_slot_unless_told_otherwise(tmp_path):
    svc = service(tmp_path)
    assert svc.env_vars({'PATH': 'x'})['OLLAMA_NUM_PARALLEL'] == '1'
    chosen = svc.env_vars({'PATH': 'x', 'OLLAMA_NUM_PARALLEL': '4'})
    assert chosen['OLLAMA_NUM_PARALLEL'] == '4', 'an explicit user setting wins'
