"""Install and manage the LocalAI-owned machine-wide Ollama broker.

Fresh installs use only ``C:\\LocalAI\\ollama`` and ``C:\\LocalAI\\models``. A separately
installed Ollama is never substituted for this broker.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, Optional

from core import ollama_paths
from installer import utils
from installer.i18n import t
from launcher import config
from launcher.services.ollama import OllamaService

# 공식 설치기가 안 되는 환경에서만 쓰는 최후 폴백.
OLLAMA_ZIP_URL = (
    "https://github.com/ollama/ollama/releases/latest/download/"
    "ollama-windows-amd64.zip"
)


class _InstallerLogger:
    def info(self, msg: str) -> None:
        utils.info(msg)

    def ok(self, msg: str) -> None:
        utils.ok(msg)

    def warn(self, msg: str) -> None:
        utils.warn(msg)

    def error(self, msg: str) -> None:
        utils.err(msg)


def _exe(paths: Dict[str, Path]) -> Path:
    return paths["ollama"] / "ollama.exe"


def _service(env: Path, model_dir: Path) -> OllamaService:
    return OllamaService(env, logger=_InstallerLogger(), model_dir=model_dir)


def prepare_install(env: Path, model_dir: Path) -> None:
    """Ensure port 11434 is not owned by an unrelated Ollama before setup."""
    svc = _service(Path(env), Path(model_dir))
    if not svc.prepare_install():
        raise RuntimeError(svc.last_error or "Another Ollama service is using the configured port")


def find_existing(paths: Dict[str, Path]) -> Optional[Path]:
    """LocalAI-managed Ollama already present in the shared broker directory."""
    folder = Path(paths["ollama"])
    for name in ollama_paths.executable_names():
        candidate = folder / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _is_windows() -> bool:
    """One seam for the platform test.

    Patching ``os.name`` itself is not a substitute: ``pathlib`` reads it on
    every ``Path()``, so a test that flips it globally makes the rest of this
    function raise on any other OS instead of exercising it.
    """
    return os.name == "nt"


def install_official(target: Optional[Path] = None, model_dir: Optional[Path] = None) -> Optional[Path]:
    """Run OllamaSetup into the LocalAI broker directory.

    Pass OLLAMA_MODELS explicitly to the installer process as defense in depth:
    if the installer starts its tray/server before setup returns, that process
    must already inherit the LocalAI shared model store.
    """
    if not _is_windows():
        utils.warn("공식 Ollama 설치기는 Windows 전용입니다.")
        return None
    target = Path(target or ollama_paths.PROJECT_INSTALL_DIR)

    # Do not stage the installer beside C:\\LocalAI\\ollama. A normal desktop process
    # may not be allowed to create files at the drive root even though the
    # official installer itself can negotiate what it needs. A closed temporary
    # file also works under pythonw.exe, where there is no console.
    handle = tempfile.NamedTemporaryFile(
        prefix="LocalAI-OllamaSetup-", suffix=".exe", delete=False
    )
    installer = Path(handle.name)
    handle.close()

    try:
        try:
            utils.download_with_progress(ollama_paths.SETUP_URL, installer, "Ollama")
        except (OSError, RuntimeError) as exc:
            utils.warn("공식 Ollama 설치기 다운로드 실패: " + str(exc))
            return None

        utils.info("공식 Ollama 를 설치합니다: " + str(target))
        try:
            child_env = os.environ.copy()
            if model_dir is not None:
                child_env["OLLAMA_MODELS"] = str(Path(model_dir))
            # OllamaSetup may launch its app/server before the installer exits.
            # Give that first process the same local-only broker policy as the
            # server LocalAI would start itself.
            child_env["OLLAMA_NO_CLOUD"] = "1"
            child_env["OLLAMA_NOPRUNE"] = "1"
            child_env["OLLAMA_HOST"] = f"{config.OLLAMA_HOST}:{config.OLLAMA_PORT}"
            result = subprocess.run(
                ollama_paths.setup_command(installer, target),
                check=False,
                env=child_env,
                creationflags=config.WIN_CREATE_NO_WINDOW,
            )
        except OSError as exc:
            utils.warn("공식 설치기 실행 실패: " + str(exc))
            return None

        if result.returncode != 0:
            utils.warn("공식 설치기가 코드 %s 로 끝났습니다." % result.returncode)
            return None
        found = None
        for name in ollama_paths.executable_names():
            candidate = target / name
            try:
                if candidate.is_file():
                    found = candidate
                    break
            except OSError:
                continue
        if found is None:
            utils.warn("설치 후에도 LocalAI 공용 경로에서 ollama 실행 파일을 찾지 못했습니다.")
        if not disable_login_autostart():
            utils.warn("Ollama 로그인 자동시작 바로가기를 제거하지 못했습니다. "
                       "작업 관리자 > 시작 앱에서 Ollama를 비활성화하세요.")
        return found
    finally:
        try:
            installer.unlink(missing_ok=True)
        except OSError:
            pass


def disable_login_autostart() -> bool:
    """Remove Ollama's per-user login shortcut for the installing account.

    LocalAI owns broker startup. Ollama's Windows app creates a Startup shortcut
    during installation/first launch; leaving it enabled can start 11434 before
    LocalAI has applied the managed store policy on the next sign-in.
    """
    if not _is_windows():
        return True
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        return False
    shortcut = (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "Ollama.lnk"
    )
    # The installer starts the app asynchronously. Give it a short chance to
    # create the shortcut, then remove it. Missing is already the desired state.
    import time
    for _ in range(20):
        try:
            if shortcut.exists():
                shortcut.unlink()
                return not shortcut.exists()
        except OSError:
            return False
        time.sleep(0.1)
    return not shortcut.exists()


#: Where Windows keeps the accounts' profile folders, by SID.
PROFILE_LIST_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"
#: Startup folder below a profile, and Ollama's login entry in it.
STARTUP_ENTRY = Path("AppData", "Roaming", "Microsoft", "Windows", "Start Menu",
                     "Programs", "Startup", "Ollama.lnk")


def _profile_dirs():
    """Every local account's profile folder (SIDs of real accounts only)."""
    try:
        import winreg
    except ImportError:
        return []
    folders = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PROFILE_LIST_KEY) as key:
            index = 0
            while True:
                try:
                    sid = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                if not sid.startswith("S-1-5-21-"):
                    continue  # SYSTEM, LocalService, NetworkService
                try:
                    with winreg.OpenKey(key, sid) as profile:
                        value, _kind = winreg.QueryValueEx(profile, "ProfileImagePath")
                except OSError:
                    continue
                if isinstance(value, str) and value.strip():
                    folders.append(Path(os.path.expandvars(value.strip())))
    except OSError:
        return []
    return folders


def disable_login_autostart_everywhere(profiles=None) -> list:
    """Remove Ollama's login entry from every account. Returns what was left.

    disable_login_autostart covers the account running setup. An account that
    installed Ollama for itself keeps its own entry, and that tray app takes
    11434 at sign-in, serving that account's per-user store before LocalAI's
    broker is started - so every program on the machine, LocalAI's included,
    talked to a server without the shared models. That account's Ollama stays
    installed and starts when opened; only its start at sign-in goes. Another
    account's profile is writable only by an administrator, so entries that
    could not be removed are returned for the log rather than raising.
    """
    if not _is_windows():
        return []
    left = []
    for profile in (_profile_dirs() if profiles is None else profiles):
        entry = Path(profile) / STARTUP_ENTRY
        try:
            present = entry.exists()
        except OSError:
            continue  # a profile this account may not look into says nothing
        if not present:
            continue
        try:
            entry.unlink()
        except OSError:
            left.append(entry)
    return left


def link_profile_stores(model_dir: Path, profiles=None) -> dict:
    """Point every account's default Ollama store at the shared one.

    Returns {profile: what link_profile_store found}. Setup runs it for every
    profile, so an account that has not opened LocalAI yet is covered too;
    each launch of LocalAI does it again for its own account (connect_account),
    which needs no administrator.
    """
    from integrations.ollama import sharing
    if not _is_windows():
        return {}
    return {Path(profile): sharing.link_profile_store(Path(profile), Path(model_dir))
            for profile in (_profile_dirs() if profiles is None else profiles)}


def connect_account(model_dir: Path, home: Optional[Path] = None) -> str:
    """What one account's launch does for it, without administrator: its
    default store points at the shared one, and its own Ollama does not take
    11434 at its next sign-in."""
    from integrations.ollama import sharing
    if not _is_windows():
        return ""
    home = Path(home) if home is not None else ollama_paths.home()
    status = sharing.link_profile_store(home, Path(model_dir))
    disable_login_autostart_everywhere([home])
    return status


def publish_executable_path(paths: Dict[str, Path]) -> bool:
    """Make the shared broker the ``ollama`` every account finds first."""
    from integrations.ollama import sharing
    folder = Path(paths["ollama"])
    if sharing.publish_machine_path(folder):
        return True
    utils.warn("시스템 PATH 맨 앞에 공용 Ollama 경로를 넣지 못했습니다(관리자 권한 필요): %s"
               % folder)
    return False


def _report_profile_links(results: dict) -> None:
    from integrations.ollama import sharing
    for profile, status in results.items():
        store = profile / ".ollama" / "models"
        if status == sharing.LINKED:
            utils.ok("공용 모델 폴더로 연결했습니다: %s" % store)
        elif status == sharing.HOLDS_MODELS:
            utils.warn("이 계정이 받은 모델이 있어 연결하지 않았습니다: %s" % store)
        elif status == sharing.OTHER_LINK:
            utils.info("다른 폴더로 연결돼 있어 그대로 둡니다: %s" % store)
        elif status == sharing.LINK_FAILED:
            utils.warn("공용 모델 폴더로 연결하지 못했습니다: %s" % store)


def install(paths: Dict[str, Path]) -> Path:
    """Ensure the shared LocalAI-managed Ollama broker exists."""
    utils.section(t("install.ollama_section"))

    existing = find_existing(paths)
    if existing is not None:
        utils.ok(t("install.ollama_already", path=str(existing)))
        return existing

    official = install_official(paths["ollama"], paths["models"])
    if official is not None:
        utils.ok(t("install.ollama_done", path=str(official)))
        return official

    utils.warn("공식 설치를 완료하지 못해 같은 공용 폴더에 포터블 Ollama 로 대체합니다.")
    install_portable(paths)
    return _exe(paths)


def _extract_portable(zip_path: Path, exe: Path) -> None:
    """Unpack the archive so that ``exe`` appears only once everything else did.

    The executable is what later runs take as proof of a finished install, so
    an extraction cut short (full disk, closed window) must not leave it there.
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        members = zf.infolist()
        zf.extractall(exe.parent, [item for item in members if item.filename != exe.name])
        for item in members:
            if item.filename != exe.name:
                continue
            partial = exe.with_name(exe.name + ".part")
            try:
                with zf.open(item) as source, open(partial, "wb") as output:
                    shutil.copyfileobj(source, output)
                os.replace(partial, exe)
            finally:
                partial.unlink(missing_ok=True)


def install_portable(paths: Dict[str, Path]):
    exe = _exe(paths)
    if exe.exists():
        utils.ok(t("install.ollama_already", path=str(exe)))
        return

    zip_path = paths["ollama"] / "ollama-windows-amd64.zip"
    utils.download_with_progress(OLLAMA_ZIP_URL, zip_path, "Ollama Portable")

    utils.info(t("install.ollama_extracting"))
    try:
        _extract_portable(zip_path, exe)
    finally:
        zip_path.unlink(missing_ok=True)

    if not exe.exists():
        utils.err(f"ollama.exe not found: {exe}")
        raise RuntimeError("Ollama extraction failed")
    utils.ok(t("install.ollama_done", path=str(exe)))


def is_running() -> bool:
    return OllamaService.is_running()


def persist_store(paths: Dict[str, Path]) -> str:
    """Write the model path where Windows keeps it, not just into one child.

    The installer used to hand OLLAMA_MODELS to the server it launched and stop
    there. Nothing else that starts Ollama inherits a child-process variable -
    least of all the Startup entry Windows runs at login - so the very first
    reboot left the server reading its own empty default while the whole
    library sat in the store this installer had just filled.
    """
    svc = _service(paths["env"], paths["models"])
    scope = svc.persist_store_setting()
    if not scope:
        utils.warn('모델 경로를 Windows 설정에 저장하지 못했습니다: %s' % paths["models"])
    return scope


def start_service(paths: Dict[str, Path]):
    utils.section(t("install.ollama_service_section"))
    persist_store(paths)
    publish_executable_path(paths)
    for entry in disable_login_autostart_everywhere():
        utils.warn("다른 계정의 Ollama 로그인 자동시작을 끄지 못했습니다: %s" % entry)
    _report_profile_links(link_profile_stores(paths["models"]))
    svc = _service(paths["env"], paths["models"])
    if svc.ensure_running(boot_timeout=30):
        disable_login_autostart()
        return
    # Setup is an explicit maintenance operation and holds the machine-wide
    # runtime lock. If the canonical broker is already running on a proven
    # different store, repair that mismatch here before any model pull occurs.
    if svc.is_running() and svc.restart_for_store():
        disable_login_autostart()
        return
    raise RuntimeError(svc.last_error or "Managed Ollama service start failed")
