"""Shared module entrypoints and process initialization outside the app layer."""
from pathlib import Path
import runpy
import sys


def initialize_language(project_root, language=None):
    from installer.lang_setup import initialize_language as initialize
    initialize(Path(project_root), override=language)


def bootstrap_first_run(runtime_root, app_dir, project_root, env_dir):
    """이 Windows 기기에 LocalAI 정책이 아직 없으면 첫 계정을 등록한다(설치 단계 위임).
    앱 화면 층이 installer를 직접 불러오지 않도록 여기서 감싼다."""
    from installer.steps.machine import bootstrap_first_run as bootstrap
    return bootstrap(runtime_root, app_dir, project_root, env_dir)


def connect_account_to_shared_ollama(model_dir=None):
    """Point this account's default Ollama store at the shared one and keep
    its own Ollama from taking 11434 at sign-in (installer.steps.ollama.
    connect_account). Needs no administrator, so every account gets it on its
    first launch. Never stops the application."""
    try:
        from installer.steps import ollama
        if model_dir is None:
            from project_paths import MODEL_STORAGE_DIR as model_dir
        return ollama.connect_account(Path(model_dir))
    except Exception:
        return ''


def reconcile_shared_ollama(*, lock_held=False, start=True, strict=False):
    from project_paths import MODEL_STORAGE_DIR
    from services.system.ollama_startup import reconcile
    return reconcile(MODEL_STORAGE_DIR, lock_held=lock_held, start=start, strict=strict)


def install_exit_hooks(project_root):
    """Install the process-wide shutdown hooks used by managed runtimes.

    WARP, Tor and the sandbox register their container teardown through
    ``lifelog.register_cleanup``. Those callbacks are only ever run by the
    atexit and signal handlers installed here, so a shell that skips this
    leaves Docker containers running once its window is closed. Installing
    twice is a no-op, and a failure here must not stop the application.
    """
    try:
        from launcher.core import lifelog
        lifelog.install_global_hooks(Path(project_root))
    except Exception:
        return False
    install_docker_sweep(project_root)
    return True


def install_docker_sweep(project_root):
    """Register the one Docker leftover sweep used by every application shell."""
    try:
        from project_paths import USER_DATA_DIR
        from launcher.core import docker_maint
    except Exception:
        return False
    try:
        return bool(docker_maint.register_exit_sweep(USER_DATA_DIR))
    except Exception:
        return False


def run_exit_cleanups():
    """Run the registered teardown now instead of leaving it to atexit.

    Doing it while the process is still healthy keeps container shutdown
    inside the window the user is waiting on, and the one-shot guard in
    lifelog makes the later atexit pass a no-op.
    """
    lifelog = sys.modules.get('launcher.core.lifelog')
    if lifelog is None:
        return False
    try:
        lifelog.shutdown_then_exit()
    except Exception:
        return False
    return True


def run_module_entry(module, arguments):
    if module not in ('launcher', 'installer'):
        raise ValueError('unsupported module entrypoint')
    from project_paths import RUNTIME_LOCK_PATH
    from services.network.ownership import RuntimeOwner
    owner = RuntimeOwner(RUNTIME_LOCK_PATH)
    owner.acquire()
    previous=sys.argv
    try:
        sys.argv=[module,*arguments]
        if module == 'launcher':
            try:
                diagnostic = reconcile_shared_ollama(lock_held=True, strict=True)
            except (OSError, RuntimeError, ValueError) as exc:
                if sys.stderr is not None:
                    print(str(exc), file=sys.stderr)
                return 3
            if diagnostic and sys.stderr is not None:
                print(diagnostic, file=sys.stderr)
        try:
            runpy.run_module(module,run_name='__main__')
        except SystemExit as exc:
            return int(exc.code or 0)
        return 0
    finally:
        try:
            # Module cleanup must finish before another app may change the network.
            lifelog = sys.modules.get('launcher.core.lifelog')
            if module == 'launcher' and lifelog is not None:
                lifelog.shutdown_then_exit()
        finally:
            sys.argv=previous
            owner.release()
