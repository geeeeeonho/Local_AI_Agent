"""Read and repair the LocalAI machine-shared model store.

``core.models.sharing`` decides whether LocalAI accounts can read - and only
administrators change - the shared library. The LocalAI broker receives its store path explicitly. Publishing
``OLLAMA_MODELS`` remains a separate best-effort convenience for standalone
Ollama CLI/Tray processes.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from core.models import sharing as policy
from core.models.sharing import Sharing, VARIABLE
from integrations.windows import acl

__all__ = ['read', 'repair', 'Sharing', 'VARIABLE', 'principal_sid',
           'ensure_readable', 'ensure_read_only', 'OWNER_RIGHTS_SID',
           'publish_machine_variable', 'publish_user_variable',
           'publish_variable', 'publish_machine_path', 'link_profile_store',
           'describe']

# The local Users group, by SID so it works on a non-English Windows.
BUILTIN_USERS_SID = policy.USERS_SID
#: OWNER RIGHTS: replaces a file owner's implicit READ_CONTROL/WRITE_DAC, so an
#: account that once pulled a blob cannot re-grant itself write on it.
OWNER_RIGHTS_SID = 'S-1-3-4'
# One copy of the console plumbing: the private records folder under the same
# root asks the opposite question of the same tool.
_run = acl.run


def principal_sid() -> str:
    """Who "every account" is: BUILTIN\\Users, or LocalAI-Users when an
    administrator limited access to members (``core.machine``)."""
    try:
        import project_paths
        from core import machine
        from integrations.windows import machine as windows
        policy = machine.load(project_paths.machine_policy_path())
        if policy is not None and acl.on_windows():
            # A tampered users_group_sid must not redirect "every account".
            policy = windows.trusted_policy(policy, members=False)
    except Exception:
        policy = None
    return policy.principal() if policy is not None else BUILTIN_USERS_SID


def _users_access(model_dir: Path) -> tuple[bool | None, bool | None]:
    """Return (readable, manageable) for BUILTIN\\Users from one ACL read."""
    if not model_dir.exists():
        return None, None
    text = acl.saved_sddl(model_dir)
    if text is None:
        return None, None
    principal = principal_sid()
    for line in text.splitlines():
        descriptor = line.strip()
        readable = policy.readable_from_sddl(descriptor, principal)
        manageable = policy.manageable_from_sddl(descriptor, principal)
        if readable is not None or manageable is not None:
            return readable, manageable
    return None, None


def read(model_dir=None, *, windows=None) -> Sharing:
    """What is actually true about this store on this machine."""
    from core import ollama_paths
    if model_dir is None:
        from project_paths import MODEL_STORAGE_DIR
        model_dir = MODEL_STORAGE_DIR
    model_dir = Path(model_dir)
    if not acl.on_windows(windows):
        return Sharing(path=str(model_dir),
                       intended_shared=model_dir == ollama_paths.SHARED_MODELS_DIR,
                       per_user_path=ollama_paths.is_per_user_store(model_dir),
                       windows=False)
    readable, manageable = _users_access(model_dir)
    return Sharing(
        path=str(model_dir),
        intended_shared=model_dir == ollama_paths.SHARED_MODELS_DIR,
        readable_by_users=readable,
        manageable_by_users=manageable,
        per_user_path=ollama_paths.is_per_user_store(model_dir),
        windows=True,
    )


def ensure_readable(model_dir: Path, *, windows=None) -> bool:
    """Grant BUILTIN\\Users inheritable read/execute, keeping existing ACLs.

    Used for the shared runtime/Ollama directories. The model store uses
    ensure_read_only, which also removes an older Modify grant.
    """
    if not acl.on_windows(windows):
        return True
    result = _run(['icacls', str(model_dir), '/grant',
                   '*%s:(OI)(CI)(RX)' % principal_sid(), '/T', '/Q'])
    return result is not None and result.returncode == 0


def ensure_read_only(model_dir: Path, *, windows=None) -> bool:
    """Ordinary accounts read the model store; only administrators change it.

    Removes every explicit grant to the "every account" principal (the old
    ``(OI)(CI)(M)`` grant included), gives it inheritable read/execute, and
    limits a file owner's implicit rights to read/execute. Administrators keep
    full control through the root ACL; ownership itself is reset to
    Administrators by the elevated program-protection repair.
    """
    if not acl.on_windows(windows):
        return True
    principal = principal_sid()
    commands = [
        ['icacls', str(model_dir), '/remove:g', '*' + principal, '/T', '/C', '/Q'],
        ['icacls', str(model_dir), '/grant', '*%s:(OI)(CI)(RX)' % principal,
         '/grant', '*%s:(OI)(CI)(RX)' % OWNER_RIGHTS_SID, '/Q'],
    ]
    for command in commands:
        result = _run(command)
        if result is None or result.returncode != 0:
            return False
    return True


def publish_machine_variable(model_dir: Path, *, windows=None) -> bool:
    """Best-effort compatibility for Ollama launched outside LocalAI.

    The LocalAI-managed broker does not require this value because its child
    environment always receives the canonical model store. Machine scope still
    helps a user who opens the standalone Ollama CLI/Tray directly.
    """
    if not acl.on_windows(windows):
        return True
    result = _run(['setx', VARIABLE, str(model_dir), '/M'])
    ok = result is not None and result.returncode == 0
    if ok:
        _announce_environment_change()
    return ok


def publish_user_variable(model_dir: Path, *, windows=None) -> bool:
    """Point this account's Ollama here. No administrator needed."""
    if not acl.on_windows(windows):
        return True
    result = _run(['setx', VARIABLE, str(model_dir)])
    ok = result is not None and result.returncode == 0
    if ok:
        _announce_environment_change()
    return ok


def publish_variable(model_dir: Path, *, windows=None) -> str:
    """Make the store stick for every future Ollama start. Returns the scope.

    ``'machine'``, ``'user'`` or ``''`` for neither. This is the step that was
    missing everywhere: the installer only ever passed OLLAMA_MODELS to the
    server it launched itself, as a child-process variable. Nothing else that
    starts Ollama - the Startup entry Windows runs at login, the tray app, the
    user typing ``ollama serve`` - inherits that, so after the first reboot the
    server reads its own empty default and the whole library disappears from
    view. Machine scope needs administrator; user scope does not and is enough
    for the account actually using the program.
    """
    if not acl.on_windows(windows):
        return 'machine'
    if publish_machine_variable(model_dir, windows=windows):
        return 'machine'
    if publish_user_variable(model_dir, windows=windows):
        return 'user'
    return ''


MACHINE_ENVIRONMENT_KEY = r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'


def _path_with_first(value: str, folder) -> str:
    """``value`` (a PATH) with ``folder`` first and nowhere else.

    Windows builds a process's PATH as the machine's entries, then the
    account's own, so a folder first in the machine PATH wins over an Ollama
    an account installed for itself (its installer adds itself to that
    account's PATH only). Nothing else in the PATH moves or goes.
    """
    from core import ollama_paths
    entries = [entry for entry in str(value or '').split(';') if entry.strip()]
    kept = [entry for entry in entries
            if not ollama_paths._same_windows_path(entry, folder)]
    return ';'.join([str(folder)] + kept)


def _read_machine_path():
    """(value, registry type) of the machine PATH, or None when unreadable."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, MACHINE_ENVIRONMENT_KEY) as key:
            value, kind = winreg.QueryValueEx(key, 'Path')
    except (OSError, ImportError):
        return None
    return (value, kind) if isinstance(value, str) else None


def _write_machine_path(value: str, kind) -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, MACHINE_ENVIRONMENT_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, 'Path', 0, kind, value)
    except (OSError, ImportError):
        return False
    return True


def _announce_environment_change() -> None:
    """Tell running programs (Explorer first) the saved environment changed,
    so a program started from them afterwards gets the new PATH without a
    sign-out. Best effort: the value is saved either way."""
    try:
        import ctypes
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
        result = ctypes.c_ulong()
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, 'Environment', SMTO_ABORTIFHUNG,
            5000, ctypes.byref(result))
    except Exception:
        pass


def publish_machine_path(folder: Path, *, windows=None) -> bool:
    """Put the shared Ollama first in the machine PATH, for every account.

    The broker's folder was on the PATH only of the account that installed it
    (OllamaSetup is per user), so a program that starts ``ollama`` itself -
    another app, a script, ``ollama serve`` typed by hand - found no Ollama on
    any other account, or found that account's own copy serving its own
    per-user store. Written with winreg, not ``setx``: setx cuts a value at
    1024 characters, and a machine PATH is often longer. Needs administrator.
    """
    if not acl.on_windows(windows):
        return True
    current = _read_machine_path()
    if current is None:
        return False
    value, kind = current
    wanted = _path_with_first(value, folder)
    if wanted == value:
        return True
    if not _write_machine_path(wanted, kind):
        return False
    _announce_environment_change()
    return True


# What link_profile_store found and did.
LINKED = 'linked'
ALREADY_LINKED = 'already'
HOLDS_MODELS = 'holds-models'
OTHER_LINK = 'other-link'
NO_STORE = 'no-store'
LINK_FAILED = 'failed'


def _is_link(path: Path) -> bool:
    """A symlink, or a directory junction (which ``islink`` does not see)."""
    if os.path.islink(path):
        return True
    try:
        tag = getattr(os.lstat(path), 'st_reparse_tag', 0)
    except OSError:
        return False
    return tag == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', -1)


def _link_target(path: Path) -> str:
    target = os.readlink(path)
    # A junction reads back in NT form: \\?\C:\LocalAI\models.
    return target[4:] if target.startswith('\\\\?\\') else target


def _same_folder(left, right) -> bool:
    return (os.path.normcase(os.path.abspath(str(left)))
            == os.path.normcase(os.path.abspath(str(right))))


def _holds_files(folder: Path) -> bool:
    for _root, _dirs, files in os.walk(folder):
        if files:
            return True
    return False


def _remove_empty_tree(folder: Path) -> None:
    for root, dirs, _files in os.walk(folder, topdown=False):
        for name in dirs:
            os.rmdir(os.path.join(root, name))
    os.rmdir(folder)


def _make_link(link: Path, target: Path, windows=None) -> None:
    """A directory junction on Windows: unlike a symlink it needs neither
    administrator nor Developer Mode, so each account can make its own."""
    if acl.on_windows(windows):
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def link_profile_store(home: Path, store: Path, *, windows=None) -> str:
    """Point an account's default Ollama store at the shared one.

    Ollama's default is ``<home>/.ollama/models``. Programs that ask the
    server, or start ``ollama`` with OLLAMA_MODELS, already reach the shared
    store; a program that opens that folder itself - an importer reading the
    manifests, a tool linking blobs into another runner - found it empty on
    every account but the one that pulled. A junction there sends it to the
    shared library too.

    Only a store with nothing in it is turned: models an account pulled for
    itself, or a link it made elsewhere, are its own and are left as they
    are. ``.ollama`` itself (the account's key, history) is not touched.
    """
    store, models = Path(store), Path(home) / '.ollama' / 'models'
    if not store.is_dir():
        return NO_STORE
    if _is_link(models):
        try:
            target = _link_target(models)
        except OSError:
            return OTHER_LINK
        return ALREADY_LINKED if _same_folder(target, store) else OTHER_LINK
    try:
        if models.exists():
            if _holds_files(models):
                return HOLDS_MODELS
            # Ollama makes blobs/ and manifests/ on its first start.
            _remove_empty_tree(models)
        models.parent.mkdir(parents=True, exist_ok=True)
        _make_link(models, store, windows=windows)
    except OSError:
        return LINK_FAILED
    return LINKED


def repair(model_dir=None, *, windows=None) -> dict:
    """Make the store readable by every account and writable only by admins.

    Safe to run at any time and safe to run twice; the ACL step is idempotent.
    Machine-scope OLLAMA_MODELS is an external-Ollama compatibility setting,
    not a LocalAI sharing requirement.
    Returns the state afterwards so a caller can tell the user whether it
    worked without guessing.
    """
    if model_dir is None:
        from project_paths import MODEL_STORAGE_DIR
        model_dir = MODEL_STORAGE_DIR
    model_dir = Path(model_dir)
    before = read(model_dir, windows=windows)
    done, failed = [], []
    for name, action in (
        ('read_only', lambda: ensure_read_only(model_dir, windows=windows)),
    ):
        (done if action() else failed).append(name)
    after = read(model_dir, windows=windows)
    return {'path': str(model_dir), 'repaired': tuple(done), 'failed': tuple(failed),
            'before': before, 'after': after,
            'every_account': after.every_account,
            'blockers': after.blockers}


def _published_variable(hive, subkey):
    """Read a Windows environment registry value for future processes."""
    try:
        import winreg
        with winreg.OpenKey(hive, subkey) as key:
            value, _kind = winreg.QueryValueEx(key, VARIABLE)
            return value.strip().strip('"') if isinstance(value, str) else ''
    except FileNotFoundError:
        return ''
    except (OSError, ImportError):
        return None


def external_store_settings(model_dir=None, *, windows=None) -> dict:
    """Report standalone Ollama's persistent per-user/machine model path.

    A per-user override takes precedence over machine scope. This never
    changes the currently running Ollama server's inherited environment.
    """
    from core import ollama_paths
    path = Path(model_dir) if model_dir is not None else ollama_paths.SHARED_MODELS_DIR
    result = {'path': str(path), 'supported': False, 'connected': None,
              'machine': None, 'user': None, 'effective': None,
              'user_conflict': False}
    if not acl.on_windows(windows):
        return result
    try:
        import winreg
    except ImportError:
        return result
    user = _published_variable(winreg.HKEY_CURRENT_USER, 'Environment')
    machine = _published_variable(
        winreg.HKEY_LOCAL_MACHINE,
        r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')
    effective = ((user or machine) if user is not None and machine is not None
                 else None)
    result.update(supported=True, user=user, machine=machine, effective=effective)
    if effective is not None:
        result['connected'] = bool(
            effective and ollama_paths._same_windows_path(effective, path))
    result['user_conflict'] = bool(
        user and not ollama_paths._same_windows_path(user, path))
    return result


def connect_external_store(model_dir=None, *, windows=None) -> dict:
    """Repair machine and current-user settings independently.

    ok describes this account; machine_ok describes the machine default.
    Neither proves the inherited environment of an already running server.
    """
    from core import ollama_paths
    path = Path(model_dir) if model_dir is not None else ollama_paths.SHARED_MODELS_DIR
    before = external_store_settings(path, windows=windows)
    if not before['supported']:
        return {'ok': False, 'machine_ok': False, 'scope': '', 'before': before,
                'after': before, 'message': 'Windows 환경변수 상태를 확인할 수 없습니다.'}
    same = ollama_paths._same_windows_path
    machine_ok = bool(before['machine'] and same(before['machine'], path))
    scope = 'existing' if before['connected'] is True else ''
    if not machine_ok and publish_machine_variable(path, windows=windows):
        scope = 'machine'
    current = external_store_settings(path, windows=windows)
    if current['connected'] is not True or current['user_conflict']:
        if publish_user_variable(path, windows=windows):
            scope = 'user' if scope != 'machine' else scope
    after = external_store_settings(path, windows=windows)
    machine_ok = bool(after['machine'] and same(after['machine'], path))
    ok = after['connected'] is True
    if not ok:
        msg = '현재 계정의 Ollama 공용 경로를 저장하거나 검증하지 못했습니다.'
    elif not machine_ok:
        msg = '현재 계정은 연결됐지만 시스템 환경변수는 아직 교정되지 않았습니다.'
    else:
        msg = '공용 경로 연결 완료 · 기존 터미널/Ollama는 다시 시작해야 적용됩니다.'
    return {'ok': ok, 'machine_ok': machine_ok, 'scope': scope,
            'before': before, 'after': after, 'message': msg}


# Sentences for the screen, keyed by what the policy found.
_MESSAGES = {
    policy.PER_USER_PATH:
        '이 저장소는 한 계정의 프로필 안에 있습니다. 다른 Windows 계정은 같은 '
        '모델을 보지 못하고 각자 다시 받습니다.',
    policy.NOT_SHARED_PATH:
        '이 저장소는 기계 공용 위치가 아닙니다. 직접 지정한 경로라면 그대로 '
        '두어도 됩니다.',
    policy.NOT_READABLE:
        '다른 계정에 읽기 권한이 없습니다.',
    policy.USERS_CAN_MODIFY:
        '관리자가 아닌 계정이 모델 파일을 바꿀 수 있습니다(변조 위험). LocalAI 관리자 계정에서 '
        '[설치 / 복구] 또는 [모델 저장소 권한 보호]를 실행하세요.',
}


def describe(state: Sharing) -> tuple:
    """One sentence per blocker, in the order the policy reports them."""
    return tuple(_MESSAGES[key] for key in state.blockers if key in _MESSAGES)
