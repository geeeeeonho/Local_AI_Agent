"""Application contracts tested with real state files and injected runtime I/O."""
from pathlib import Path
from types import SimpleNamespace
import threading
import pytest


class Backend:
    def __init__(self, root):
        self.root = root
        self.calls = []
        self.health_calls = []
        self.ready = True
        self.images = True
        self.mode = 'warp'
        # A machine with no model installed is a real state, but it is not the
        # default one: Chat now refuses at step 2 rather than after preparing
        # the network and Docker, so a stub that serves nothing cannot start.
        self.installed = ['qwen3:8b']
        self.inference = SimpleNamespace(model_dir=root / 'models',
            client=SimpleNamespace(list_models=lambda: [{'name': tag} for tag in self.installed],
                                   pull=self.pull, remove=self.remove),
            local_models=lambda: list(self.installed),
            ensure_running=lambda: 'http://127.0.0.1:11434')
        self.inference.model_dir.mkdir(exist_ok=True)
    def pull(self, name, progress=None, cancel=None): self.calls.append(('pull', name))
    def remove(self, name): self.calls.append(('remove', name))
    def health(self, max_age=None):
        # Kept out of `calls`, which records side effects; health has none.
        self.health_calls.append(max_age)
        return {'ollama': True, 'docker': False, 'chat_image': True, 'chat': False, 'search': False}
    def prepare_network(self, mode, log):
        self.calls.append(('prepare', mode)); self.mode = mode; return self.ready
    def current_mode(self): return self.mode
    def prepare_model_runtime(self):
        self.calls.append(('ollama_prepare',))
        return 'http://127.0.0.1:11434'
    def search_start(self, mode, log): self.calls.append(('search', mode)); return True
    def search_stop(self): self.calls.append(('search_stop',)); return True
    def chat_image_exists(self): return self.images
    def chat_active_model(self):
        chats=[call[1] for call in self.calls if call[0]=='chat']
        return chats[-1] if chats else ''
    def chat_start(self, model, log, cancel): self.calls.append(('chat', model)); return 'http://127.0.0.1:3001'
    def agent_open(self, presenter, network, project):
        from test_desktop_session import binding
        self.calls.append(('agent', network, project))
        return binding()[0]
    def agent_stop(self): self.calls.append(('agent_stop',)); return True
    def chat_stop(self): self.calls.append(('chat_stop',)); return True
    def maintenance(self, key, presenter): self.calls.append(('maintenance', key))
    accounts = {'available': True, 'is_admin': True, 'access': 'everyone', 'groups_ready': True,
                'rows': [{'name': 'ghwork', 'sid': 'S-1-5-21-1-2-3-1001', 'disabled': False,
                          'admin': True, 'member': False, 'allowed': True, 'records': True, 'me': True},
                         {'name': 'guest2', 'sid': 'S-1-5-21-1-2-3-1002', 'disabled': False,
                          'admin': False, 'member': False, 'allowed': True, 'records': True, 'me': False}]}
    def accounts_overview(self): return self.accounts
    def account_action(self, kind, sid=None, value=None, log=None):
        self.calls.append(('account', kind, sid, value))
        return 'done ' + kind
    store_situation = 'ready'
    def check_ollama(self, log=None):
        self.calls.append(('check_ollama',))
        if log: log('관리형 Ollama 준비 완료')
        return {'ready': True, 'situation': self.store_situation, 'message': 'ok',
                'store': str(self.inference.model_dir), 'on_disk': 3,
                'restart_needed': self.store_situation == 'unread'}
    def restart_ollama_for_store(self, log=None):
        self.calls.append(('restart_ollama',))
        return {'ok': True, 'message': '이제 모델이 보입니다'}
    def create_presenter(self, window): return SimpleNamespace(_window=window)
    def setup_command(self, options=None):
        return ['python', '-m', 'installer', '--install', '--embedded']
    def run_setup(self, options=None, log=None, cancel=None):
        options = dict(options or {})
        self.calls.append(('setup', options))
        if log:
            log('installer: shared runtime')
            log('installer: done')
        if cancel and cancel():
            raise RuntimeError('설치 / 복구가 취소되었습니다.')
        return 0


def roomy_disk(monkeypatch, free_gb=1024):
    """Give the model store a fixed, ample free space.

    Apply asks for a second press when the selection does not fit the disk, so a
    test that is not about disk space must not depend on the machine running it.
    """
    import shutil
    from collections import namedtuple
    usage = namedtuple('usage', 'total used free')
    free = int(free_gb * 1024 ** 3)
    monkeypatch.setattr(shutil, 'disk_usage', lambda path: usage(2 * free, free, free))


def make(tmp_path):
    from services.desktop import DesktopServices
    backend = Backend(tmp_path)
    env = tmp_path / 'environment'
    env.mkdir(exist_ok=True)
    svc = DesktopServices(project_root=tmp_path, env=env,
        model_dir=backend.inference.model_dir, backend=backend)
    return svc, backend


def test_composition_is_side_effect_free_until_requested(tmp_path):
    svc, backend = make(tmp_path)
    assert backend.calls == []
    assert not (tmp_path / 'user_data').exists()
    assert svc.model_dir == backend.inference.model_dir


def test_private_runtime_state_and_shared_model_lock_are_separated(tmp_path):
    svc, backend = make(tmp_path)

    state_path = svc.inference.state.store.path
    model_lock = svc.models.lock_path

    assert state_path == tmp_path / 'user_data' / 'runtime' / 'runtime-state.json'
    assert model_lock == tmp_path / 'models' / '.localai' / 'model-mutation.lock'
    assert 'cache' not in state_path.parts
    assert 'user_data' not in model_lock.parts


def test_two_accounts_using_one_store_share_the_same_model_lock(tmp_path):
    from services.desktop import DesktopServices
    backend_a = Backend(tmp_path)
    backend_b = Backend(tmp_path)
    env = tmp_path / 'environment'
    env.mkdir(exist_ok=True)

    alice = DesktopServices(
        project_root=tmp_path, env=env, model_dir=backend_a.inference.model_dir,
        data=tmp_path / 'users' / 'Alice' / 'user_data', backend=backend_a,
    )
    bob = DesktopServices(
        project_root=tmp_path, env=env, model_dir=backend_b.inference.model_dir,
        data=tmp_path / 'users' / 'Bob' / 'user_data', backend=backend_b,
    )

    assert alice.data != bob.data
    assert alice.models.lock_path == bob.models.lock_path
    assert alice.models.lock_path == tmp_path / 'models' / '.localai' / 'model-mutation.lock'
    alice.close()
    bob.close()


def test_second_account_cannot_mutate_models_while_shared_lock_is_held(tmp_path):
    from core.persistence import file_lock
    services, backend = make(tmp_path)
    lock = services.models.lock_path
    held = threading.Event()
    release = threading.Event()

    def hold_lock():
        with file_lock(lock):
            held.set()
            release.wait(timeout=5)

    owner = threading.Thread(target=hold_lock, daemon=True)
    owner.start()
    assert held.wait(timeout=2)
    try:
        with pytest.raises(RuntimeError, match='다른 LocalAI 창'):
            services.models.remove_model('test:latest')
    finally:
        release.set()
        owner.join(timeout=2)

    assert ('remove', 'test:latest') not in backend.calls
    services.close()


def test_health_does_not_start_or_repair_services(tmp_path):
    svc, backend = make(tmp_path)
    assert svc.system.health()['docker'] is False
    assert not backend.calls


@pytest.mark.parametrize('value', ['', 'off', 'garbage', 'DIRECT ', None])
def test_invalid_mode_is_not_silently_used(tmp_path, value):
    svc, backend = make(tmp_path)
    with pytest.raises(ValueError): svc.network.prepare(value)
    assert backend.calls == []
    svc.close()


def test_block_prepare_failure_prevents_chat_start(tmp_path):
    svc, backend = make(tmp_path); backend.ready = False
    with pytest.raises(RuntimeError): svc.chat.start('block')
    assert backend.calls == [('prepare', 'block')]
    assert svc.network.mode is None
    assert svc.owner.owned is False
    svc.close()


def test_chat_requires_installed_image_not_implicit_download(tmp_path):
    svc, backend = make(tmp_path); backend.images = False
    with pytest.raises(RuntimeError, match='Setup'):
        svc.chat.start('direct')
    assert not any(call[0] in ('chat', 'pull') for call in backend.calls)
    svc.close()


def test_chat_failure_before_container_releases_network_for_retry(tmp_path):
    svc, backend = make(tmp_path); backend.images = False
    with pytest.raises(RuntimeError):
        svc.chat.start('direct')
    assert svc.network.mode is None
    assert svc.owner.owned is False
    assert svc.chat.attempted is False
    svc.close()


def test_direct_chat_prepares_docker_before_image_inspection(tmp_path):
    svc, backend = make(tmp_path)
    seen = []
    backend.chat_prepare = lambda log, cancel=None: seen.append('docker-ready') or True
    original = backend.chat_image_exists
    backend.chat_image_exists = lambda: seen.append('image-check') or original()
    assert svc.chat.start('direct', search=False)
    assert seen[:2] == ['docker-ready', 'image-check']
    svc.close()


def test_cancelled_agent_setup_releases_fresh_network_lease(tmp_path):
    svc, backend = make(tmp_path)
    backend.agent_open = lambda presenter, network, project: None
    assert svc.agent.open(object(), 'direct') is None
    assert svc.network.mode is None
    assert svc.owner.owned is False
    svc.close()


def test_chat_emits_visible_preparation_stages_and_selected_model(tmp_path):
    svc, backend = make(tmp_path)
    seen = []
    unsubscribe = svc.events.subscribe('*', seen.append)
    try:
        assert svc.chat.start('direct', model='picked:tag') == 'http://127.0.0.1:3001'
    finally:
        unsubscribe()
    progress = [
        event.payload.get('message', '')
        for event in seen
        if event.topic == 'runtime.progress' and event.payload.get('service') == 'chat'
    ]
    assert any('[1/5]' in message and 'Network' in message for message in progress)
    assert any('[2/5]' in message and 'Ollama' in message for message in progress)
    assert any('[3/5]' in message and 'AnythingLLM' in message for message in progress)
    assert any('[5/5]' in message and 'verified' in message for message in progress)
    assert svc.chat.model == 'picked:tag'
    svc.close()


def test_block_chat_never_starts_search(tmp_path):
    svc, backend = make(tmp_path)
    assert svc.chat.start('block') == 'http://127.0.0.1:3001'
    assert ('prepare', 'block') in backend.calls
    assert not any(call[0] == 'search' for call in backend.calls)
    svc.close()


def test_search_disabled_in_block_even_when_called_directly(tmp_path):
    svc, backend = make(tmp_path)
    with pytest.raises(RuntimeError): svc.search.start('block')
    assert not backend.calls
    svc.close()


def test_runtime_owner_prevents_other_window_from_changing_network(tmp_path):
    first, _ = make(tmp_path); second, backend = make(tmp_path)
    first.chat.start('warp')
    with pytest.raises(RuntimeError, match='window|busy'):
        second.chat.start('block')
    assert not backend.calls
    first.close()
    assert second.chat.start('block')
    second.close()


def test_same_window_cannot_switch_live_network(tmp_path):
    svc, backend = make(tmp_path); svc.chat.start('warp')
    with pytest.raises(RuntimeError, match='active|session'):
        svc.network.prepare('block')
    assert ('prepare', 'block') not in backend.calls
    svc.close()


def test_setup_repair_streams_events_and_releases_machine_lease(tmp_path):
    svc, backend = make(tmp_path)
    seen = []
    svc.events.subscribe(
        'runtime.progress',
        lambda event: seen.append(dict(event.payload)),
    )

    result = svc.setup.repair(
        {'sandbox': False, 'build': False, 'search': True},
        cancel=lambda: False,
    )

    assert result == 0
    assert ('setup', {'sandbox': False, 'build': False, 'search': True}) in backend.calls
    assert any(item.get('service') == 'setup' and 'shared runtime' in item.get('message', '')
               for item in seen)
    assert svc.owner.owned is False


def test_setup_is_only_entry_for_explicit_model_downloads(tmp_path):
    svc, backend = make(tmp_path)
    svc.settings.set_network_mode('block')
    with pytest.raises(RuntimeError): svc.setup.install_model('test:latest')
    assert not backend.calls
    svc.settings.set_network_mode('direct')
    result = svc.setup.install_model('test:latest')
    assert ('pull', 'test:latest') in backend.calls
    assert result['model'] == 'test:latest'
    svc.close()


def test_model_removal_stays_available_in_block(tmp_path):
    svc, backend = make(tmp_path)
    svc.settings.set_network_mode('block')
    result = svc.setup.remove_model('test:latest')
    assert ('remove', 'test:latest') in backend.calls
    assert result['operation'] == 'remove'
    svc.close()


def test_failed_shutdown_keeps_runtime_owner_until_success(tmp_path):
    first, backend = make(tmp_path); second, _ = make(tmp_path)
    first.chat.start('warp')
    backend.chat_stop = lambda: False
    assert first.close() is False
    with pytest.raises(RuntimeError): second.chat.start('block')
    backend.chat_stop = lambda: True
    assert first.close() is True
    assert second.chat.start('block')
    second.close()


def test_settings_and_projects_shared_by_all_app_instances(tmp_path):
    from core.projects.model import Project
    first, _ = make(tmp_path); second, _ = make(tmp_path)
    first.settings.set_network_mode('tor', app='chat')
    first.projects.save(Project('demo', 'Demo', str(tmp_path), network_mode='block'))
    assert second.settings.network_mode(app='chat').value == 'tor'
    project = second.projects.get('demo')
    assert second.resolve_mode('chat', project=project).value == 'block'
    assert second.resolve_mode('chat', project=project, session='direct').value == 'direct'
    assert not (tmp_path / 'anythingllm').exists()
    first.close(); second.close()


def test_agent_launch_uses_same_backend_and_network_guard(tmp_path):
    svc, backend = make(tmp_path)
    p = object()
    assert svc.agent.open(p, 'tor')
    assert ('agent', 'tor', None) in backend.calls
    assert ('prepare', 'tor') in backend.calls
    svc.close()


def test_inspection_allowed_while_another_app_has_active_session(tmp_path):
    one, _ = make(tmp_path); two, _ = make(tmp_path)
    one.chat.start('block')
    assert two.system.health()['ollama']
    assert two.models.disk_usage()['models'] == 0
    one.close(); two.close()


# ── where the models go ──────────────────────────────────────────────────
def test_storage_reports_the_store_and_its_free_space(tmp_path):
    services, _ = make(tmp_path)
    try:
        store = services.models.storage()
        assert store['path'] == str(services.model_dir)
        assert store['exists'] is True
        assert store['measured_at'] == str(services.model_dir)
        assert store['free_bytes'] > 0 and store['total_bytes'] >= store['free_bytes']
    finally:
        services.close()


def test_a_store_that_does_not_exist_yet_measures_its_future_drive(tmp_path):
    """A fresh machine may not have its model directory yet, but its drive exists."""
    services, _ = make(tmp_path)
    try:
        services.models.model_dir = tmp_path / 'not' / 'created' / 'yet'
        store = services.models.storage()
        assert store['exists'] is False
        assert store['measured_at'] == str(tmp_path)
        assert store['free_bytes'] > 0
    finally:
        services.close()


def test_an_unreadable_disk_reports_unknown_rather_than_zero(tmp_path, monkeypatch):
    import shutil
    services, _ = make(tmp_path)
    try:
        def refuse(path):
            raise OSError('device not ready')
        monkeypatch.setattr(shutil, 'disk_usage', refuse)
        store = services.models.storage()
        assert store['free_bytes'] is None and store['total_bytes'] is None
        plan = services.models.plan_changes(['gemma4:12b'])
        # Unknown space must not be reported as "it fits" or "it does not".
        assert plan['free_gb'] is None and plan['fits'] is None
    finally:
        services.close()


def test_a_plan_knows_whether_it_fits_where_it_is_going(tmp_path, monkeypatch):
    import shutil
    from collections import namedtuple
    Usage = namedtuple('Usage', 'total used free')
    services, _ = make(tmp_path)
    try:
        monkeypatch.setattr(shutil, 'disk_usage',
                            lambda path: Usage(100 * 1024 ** 3, 99 * 1024 ** 3, 1024 ** 3))
        assert services.models.plan_changes(['gemma4:12b'])['fits'] is False
        monkeypatch.setattr(shutil, 'disk_usage',
                            lambda path: Usage(900 * 1024 ** 3, 0, 800 * 1024 ** 3))
        assert services.models.plan_changes(['gemma4:12b'])['fits'] is True
    finally:
        services.close()


def test_removing_everything_never_reads_as_not_fitting(tmp_path, monkeypatch):
    import shutil
    from collections import namedtuple
    Usage = namedtuple('Usage', 'total used free')
    services, _ = make(tmp_path)
    try:
        monkeypatch.setattr(shutil, 'disk_usage', lambda path: Usage(1, 1, 0))
        plan = services.models.plan_changes([])
        assert plan['install'] == [] and plan['download_gb'] == 0
        assert plan['fits'] is True
    finally:
        services.close()



def test_session_close_suppresses_stale_global_cleanup(monkeypatch, tmp_path):
    from launcher.core import lifelog
    svc, _ = make(tmp_path)
    svc.owner.acquire()
    seen = []
    monkeypatch.setattr(lifelog, "suppress_exit_cleanups", lambda: seen.append("suppress"))

    assert svc.close() is True
    assert seen == ["suppress"]
    assert svc.owner.owned is False


def test_final_cleanup_runs_while_machine_runtime_is_owned(monkeypatch, tmp_path):
    from launcher.core import lifelog
    svc, _ = make(tmp_path)
    seen = []

    def cleanup():
        seen.append(svc.owner.owned)

    monkeypatch.setattr(lifelog, "shutdown_then_exit", cleanup)

    assert svc.finalize() is True
    assert seen == [True]
    assert svc.owner.owned is False
    assert svc.finalize() is True
    assert seen == [True]
