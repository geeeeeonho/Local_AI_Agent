from pathlib import Path
from types import SimpleNamespace as NS
from enum import Enum
import pytest


class Mode(str, Enum):
    BLOCK='block'; DIRECT='direct'; WARP='warp'; TOR='tor'


def fixture(tmp_path):
    from integrations.desktop import DesktopBackend
    calls=[]
    # Mirror launcher.config's real names only. A stub that invents a constant
    # is how the desktop shipped a chat_start that crashed on a name the real
    # config never had.
    cfg=NS(OLLAMA_PORT=11434, MODEL_TAG='chosen:latest', CHAT_CONTEXT_WINDOW=4096,
           SEARXNG_CONTAINER='search', SANDBOX_CONTAINER_PREFIX='box_')
    policy=NS(NetworkMode=Mode, current_mode=lambda: Mode.WARP,
              set_mode=lambda mode: calls.append(('mode', mode)) or Mode(mode),
              ensure_block_network=lambda **kw: calls.append(('block', kw)) or True)
    docker=NS(daemon_alive=lambda: True, ensure_daemon=lambda **kw: True,
              container_running=lambda name: False)
    managed=NS(is_managed_running=lambda: True, ensure_running=lambda: True)
    modules={
        'launcher.config':cfg, 'launcher.network_policy':policy,
        'launcher.services.docker':NS(DockerService=docker),
        'launcher.services.ollama':NS(OllamaService=lambda *a,**k: managed),
        'launcher.warp_runtime':NS(image_exists=lambda: True,
             start=lambda **kw: calls.append(('warp',kw)) or False),
        'launcher.tor_runtime':NS(image_exists=lambda: True,
             start=lambda **kw: calls.append(('tor',kw)) or True),
        'launcher.searxng_runtime':NS(image_exists=lambda: True,
             start=lambda *a,**k: calls.append(('search',a,k)) or True),
    }
    backend=DesktopBackend(tmp_path/'env',tmp_path/'models',tmp_path,importer=modules.__getitem__)
    return backend, modules, calls


def test_setup_command_reflects_choices_without_a_second_ui(tmp_path):
    b,m,calls=fixture(tmp_path)
    command=b.setup_command({
        'sandbox':False,
        'build':False,
        'search':False,
        'lang':'ko',
    })
    assert '--embedded' in command
    assert '--lang' in command and 'ko' in command
    assert '--skip-sandbox' in command
    assert '--skip-build' in command
    assert '--skip-search' in command


def test_embedded_setup_inherits_desktop_language_without_prompt(tmp_path):
    from installer.i18n import get_language, set_language

    b,m,calls=fixture(tmp_path)
    previous=get_language()
    try:
        set_language('ko')
        command=b.setup_command({})
        assert command[command.index('--lang') + 1]=='ko'
    finally:
        set_language(previous)


def test_embedded_setup_reuses_the_desktop_language(monkeypatch, tmp_path):
    b,m,calls=fixture(tmp_path)
    import installer.i18n as i18n
    monkeypatch.setattr(i18n, 'get_language', lambda: 'ko')

    command=b.setup_command({
        'sandbox':True,
        'build':True,
        'search':True,
    })

    lang_index=command.index('--lang')
    assert command[lang_index + 1]=='ko'


def test_setup_runner_is_hidden_and_streamed_not_a_new_console(tmp_path):
    import inspect
    from integrations.desktop import DesktopBackend

    source=inspect.getsource(DesktopBackend.run_setup)
    assert 'CREATE_NEW_CONSOLE' not in source
    assert 'CREATE_NO_WINDOW' in source
    assert 'stdout' in source and 'subprocess.PIPE' in source
    assert 'stderr' in source and 'subprocess.STDOUT' in source


def test_checkbox_panels_never_install_global_mousewheel_handlers():
    import inspect
    pytest.importorskip('tkinter')
    from launcher.presenter.gui.panels import CheckboxPanel

    source=inspect.getsource(CheckboxPanel)
    assert 'bind_all' not in source
    assert 'bind_wheel_tree' in source


def test_docker_build_action_never_spawns_a_progress_console():
    import inspect
    from launcher.actions import docker_image

    source=inspect.getsource(docker_image.run)
    assert 'CREATE_NEW_CONSOLE' not in source
    assert 'build_image_stream' in source


def test_block_calls_canonical_quiescence_without_injected_run(tmp_path):
    """Quiescence first, then publish. A mode that failed to prepare is not the
    active mode, so ``set_mode`` may only follow a successful preparation."""
    b,m,c=fixture(tmp_path)
    assert b.prepare_network('block', print)
    assert c[0][0] == 'block' and 'run' not in c[0][1]
    assert c[1] == ('mode','block')


def test_warp_failure_is_not_converted_to_direct(tmp_path):
    b,m,c=fixture(tmp_path)
    assert not b.prepare_network('warp', print)
    assert ('mode','direct') not in c


def test_search_passes_explicit_mode_without_starting_extra_proxies(tmp_path,monkeypatch):
    b,m,c=fixture(tmp_path)
    cfg=m['launcher.config']
    cfg.SEARXNG_IMAGE='search-image';cfg.LLM_NETWORK='net';cfg.SEARXNG_HOST_PORT=8888;cfg.SEARXNG_CONTAINER_PORT=8080
    m['launcher.network_policy'].container_proxy_env=lambda mode:{'ALL_PROXY':'socks5h://llm_tor:9050'}
    from integrations.searxng import runtime
    monkeypatch.setattr(runtime,'SearchRuntime',lambda *a,**k:NS(start=lambda mode,proxy:c.append((mode,proxy)) or True))
    assert b.search_start('tor', print)
    assert c==[('tor','socks5h://llm_tor:9050')]


def test_search_refuses_block_at_integration_boundary(tmp_path):
    b,m,c=fixture(tmp_path)
    with pytest.raises(ValueError): b.search_start('block', print)
    assert not c


def test_runtime_adapter_checks_managed_ownership_before_model_api(tmp_path):
    b,m,c=fixture(tmp_path)
    m['launcher.services.ollama'].OllamaService=lambda *a,**k:NS(ensure_running=lambda:False)
    with pytest.raises(RuntimeError): b.inference.ensure_running()


def test_agent_mismatched_network_cannot_boot_runtime(tmp_path):
    b,m,c=fixture(tmp_path)
    p=NS(error=lambda text:c.append(('error',text)))
    m['launcher.actions.agent_chat']=NS(_ensure_gui=lambda p:True,
        _select_setup=lambda env,p:('profile',tmp_path,'sandbox',{'tag':'test'},Mode.DIRECT))
    assert not b.agent_open(p,'block',None)
    assert ('mode','block') in c
    assert any(x[0]=='error' for x in c)


def test_agent_selected_host_block_is_rejected_even_with_bad_adapter(tmp_path):
    b,m,c=fixture(tmp_path)
    p=NS(error=lambda text:c.append(('error',text)))
    m['launcher.actions.agent_chat']=NS(_ensure_gui=lambda p:True,
        _select_setup=lambda env,p:('profile',tmp_path,'host',{'tag':'test'},Mode.BLOCK))
    with pytest.raises(ValueError): b.agent_open(p,'block',None)


def test_agent_uses_original_runtime_coordinator_and_controller(tmp_path):
    b,m,c=fixture(tmp_path)
    p=NS(error=lambda text:None)
    old=NS(_ensure_gui=lambda p:True,
        _select_setup=lambda env,p:('profile',tmp_path,'sandbox',{'tag':'test'},Mode.TOR),
        _match_installed_model=lambda tag,p:tag,
        _launch_panel=lambda env,p,**kw:c.append(('panel',kw)))
    m['launcher.actions.agent_chat']=old
    m['launcher.agent.runtime_coordinator']=NS(
        prepare_runtime=lambda *args:c.append(('prepare_agent',args)) or True,
        RuntimeCoordinator=lambda **kw: c.append(('coordinator',kw)) or NS(**kw))
    m['launcher.agent.chat_session_controller']=NS(ChatSessionController=object)
    m['launcher.presenter.base']=NS(RISK_HIGH=3)
    m['launcher.agent.runtime_config']=NS(
        resolve_resource_limits=lambda env:('8g','4'),
        build_cmd_for_mode=lambda *a,**k:(['canonical','command'],False))
    binding=b.agent_open(p,'tor',None)
    assert binding.metadata['network']=='tor'
    assert c[0][0]=='prepare_agent'
    panel=c[-1][1]
    assert panel['command']==['canonical','command']
    assert panel['selected_network'] is Mode.TOR
    assert panel['workspace']==tmp_path


def test_bad_local_chat_url_is_not_opened(tmp_path):
    from services.system.urls import local_url
    for url in ['https://example.com', 'http://127.0.0.1.evil:3001',
                'http://user@127.0.0.1:3001','file:///etc/passwd',
                'http://127.0.0.1:3001/\r\nevil']:
        with pytest.raises(ValueError): local_url(url)
    assert local_url('http://127.0.0.1:3001') == 'http://127.0.0.1:3001'


# ── Model-only preparation must never run the account-private installer ──

def test_model_prepare_reuses_running_broker_without_reinstalling_account(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: True, is_installed=lambda: True)
    modules['launcher.services.ollama'].OllamaService=lambda *a,**kw: broker
    # fixture's importer deliberately has no installer modules. Loading one
    # would fail, which proves the running-server path stays model-only.
    assert b.prepare_model_runtime() == 'http://127.0.0.1:11434'
    assert not (tmp_path/'users').exists()


def test_existing_broker_start_failure_is_reported_not_hidden_by_full_setup(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: False, is_installed=lambda: True,
              is_running=lambda: False,
              last_error='Ollama 시작 실패: 로그 폴더에 쓸 수 없습니다')
    modules['launcher.services.ollama'].OllamaService=lambda *a,**kw: broker
    with pytest.raises(RuntimeError,match='로그 폴더에 쓸 수 없습니다'):
        b.prepare_model_runtime()
    assert not (tmp_path/'users').exists()
    assert not (tmp_path/'ollama').exists()


def test_missing_broker_installs_only_shared_resources_not_account_tree(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: False, is_installed=lambda: False,
              last_error='Ollama 미설치')
    modules['launcher.services.ollama'].OllamaService=lambda *a,**kw: broker
    expected=tmp_path/'ollama'
    modules['project_paths']=NS(OLLAMA_INSTALL_DIR=expected,
                                MODEL_STORAGE_DIR=tmp_path/'models')
    modules['installer.core.filesystem']=NS(
        ensure_shared_model_access=lambda path: calls.append(('share-models',path)),
        ensure_shared_runtime_access=lambda paths: calls.append(('share-runtime',paths)),
    )
    def guard(paths):
        assert paths == {'env': tmp_path/'env',
                         'ollama': expected, 'models': tmp_path/'models'}
        assert expected.is_dir() and (tmp_path/'models').is_dir()
        assert not (tmp_path/'users').exists()
    modules['installer.steps.ollama']=NS(
        prepare_install=lambda env,models: calls.append(('preflight',env,models)),
        install=lambda paths: (guard(paths), calls.append(('install',paths))),
        start_service=lambda paths: (guard(paths), calls.append(('start',paths))),
    )
    assert b.prepare_model_runtime() == 'http://127.0.0.1:11434'
    assert [item[0] for item in calls] == [
        'preflight','share-models','share-runtime','install','start']
    assert not (tmp_path/'users').exists()


def test_missing_broker_install_preflight_failure_does_not_touch_account(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: False, is_installed=lambda: False)
    modules['launcher.services.ollama'].OllamaService=lambda *a,**kw: broker
    modules['installer.steps.ollama']=NS(
        prepare_install=lambda *a: (_ for _ in ()).throw(
            RuntimeError('포트를 다른 프로그램이 사용 중')))
    with pytest.raises(RuntimeError, match='포트를 다른 프로그램'):
        b.prepare_model_runtime()
    assert not (tmp_path/'users').exists()


def test_known_broker_store_mismatch_can_use_guarded_repair_without_full_setup(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: False, is_installed=lambda: True,
              is_running=lambda: True,
              restart_for_store=lambda: calls.append(('store-repair',)) or True,
              last_error='모델 저장소가 다릅니다')
    modules['launcher.services.ollama'].OllamaService=lambda *args,**kw: broker
    assert b.prepare_model_runtime() == 'http://127.0.0.1:11434'
    assert calls == [('store-repair',)]
    assert not (tmp_path/'users').exists()


# ── the Models page's Ollama check reports instead of pausing ──

def test_ollama_check_reports_the_store_without_waiting_for_a_click(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: True, STORE_NOT_READ='unread',
              inspect_store=lambda: ('ready', {'served': ['a'], 'on_disk': ['a']}),
              describe_store=lambda: '모델 저장소 일치')
    modules['launcher.services.ollama']=NS(OllamaService=lambda *a,**kw: broker)
    said=[]
    result=b.check_ollama(log=said.append)
    assert result['ready'] and not result['restart_needed']
    assert said[-1] == '모델 저장소 일치'


def test_ollama_check_asks_for_a_restart_only_when_models_are_unread(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: True, STORE_NOT_READ='unread',
              inspect_store=lambda: ('unread', {'served': [], 'on_disk': ['a', 'b']}),
              describe_store=lambda: '읽고 있지 않습니다',
              restart_for_store=lambda: calls.append('restart') or True)
    modules['launcher.services.ollama']=NS(OllamaService=lambda *a,**kw: broker)
    result=b.check_ollama()
    assert result['restart_needed'] and result['on_disk'] == 2
    assert calls == [], 'nothing is restarted without the user saying yes'
    assert b.restart_ollama_for_store()['ok'] and calls == ['restart']


def test_a_failed_ollama_start_is_a_result_not_a_hang(tmp_path):
    b,modules,calls=fixture(tmp_path)
    broker=NS(ensure_running=lambda: False, last_error='포트 사용 중')
    modules['launcher.services.ollama']=NS(OllamaService=lambda *a,**kw: broker)
    result=b.check_ollama()
    assert result == {'ready': False, 'situation': 'failed', 'message': '포트 사용 중'}
