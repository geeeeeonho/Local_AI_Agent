"""Repair the fixed machine model store before ordinary application use."""
from __future__ import annotations

import os
from pathlib import Path

from integrations.ollama import migration, sharing


def _machine_configuration(target, executable, result):
    """Use one UAC prompt only for a missing machine setting/PATH entry.

    Called only for the fixed protected deployment, never a user override.
    """
    from integrations.windows import machine
    executable = Path(executable)
    path_ok = not executable.is_file() or sharing.publish_machine_path(executable.parent)
    if result["machine_ok"] and path_ok:
        return result, True
    lines = ["$ErrorActionPreference = 'Stop'"]
    if not result["machine_ok"]:
        lines.append("[Environment]::SetEnvironmentVariable('OLLAMA_MODELS', "
                     + machine.quote(target) + ", 'Machine')")
    if not path_ok:
        lines += [
            "$folder = " + machine.quote(executable.parent),
            "$key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("
            + machine.quote(sharing.MACHINE_ENVIRONMENT_KEY) + ", $true)",
            "try {",
            "  $old = [string]$key.GetValue('Path', '', "
            "[Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)",
            "  $kind = $key.GetValueKind('Path')",
            "  $entries = @($old.Split(';') | Where-Object { "
            "$_.Trim() -and $_.Trim().TrimEnd('\\') -ine $folder.TrimEnd('\\') })",
            "  $key.SetValue('Path', ((@($folder) + $entries) -join ';'), $kind)",
            "} finally { $key.Close() }",
        ]
    if machine.run_as_admin("\n".join(lines)):
        sharing._announce_environment_change()
    result = sharing.connect_external_store(target)
    path_ok = not executable.is_file() or sharing.publish_machine_path(executable.parent)
    return result, path_ok


def _initialize_control(target):
    control = target / ".localai"
    migration._directory(control)
    for name, data in (("registry.json", b"{}\n"), ("model-mutation.lock", b"\0")):
        path = control / name
        try:
            with path.open("xb") as stream:
                stream.write(data)
        except FileExistsError:
            migration._regular(path)


def reconcile(model_dir, *, lock_held=False, start=True, strict=False):
    """Reconcile settings only. Existing model files are never imported here."""
    from integrations.windows import acl
    if not acl.on_windows():
        return ""
    from core import runtime_root, ollama_paths
    from project_paths import RUNTIME_ROOT, ENV_DIR, RUNTIME_LOCK_PATH
    from integrations.windows import machine, program_security
    from installer.steps import machine as machine_step, ollama
    from launcher.services.ollama import OllamaService
    from services.network.ownership import RuntimeOwner

    target = Path(model_dir)
    if (RUNTIME_ROOT != runtime_root.WINDOWS_ROOT or
            target != runtime_root.WINDOWS_MODELS_DIR):
        return ""
    legacy = RUNTIME_ROOT / runtime_root.MODELS
    home = ollama_paths.home()
    role = machine_step.current_role(RUNTIME_ROOT)
    policy = machine.load_trusted_policy(RUNTIME_ROOT)
    if policy is None:
        message = "LocalAI 관리자 설정 후 공용 모델 저장소를 연결하세요."
        if strict:
            raise RuntimeError(message)
        return message
    svc = OllamaService(ENV_DIR, model_dir=target)
    owner = None
    warnings = []

    def blocked(message):
        if strict:
            raise RuntimeError(message)
        return message

    def acquire():
        nonlocal owner
        if not lock_held and owner is None:
            candidate = RuntimeOwner(RUNTIME_LOCK_PATH)
            candidate.acquire()
            owner = candidate

    try:
        # Only the fixed canonical store is a privileged ACL repair target.
        if program_security.verify(RUNTIME_ROOT, policy):
            if role != "admin":
                return blocked("LocalAI 관리자 계정에서 공용 모델 저장소를 먼저 복구하세요.")
            acquire()
            if svc.is_running() or svc._listener_pid() is not None:
                return blocked("공용 저장소 권한 교정 전에 실행 중인 Ollama를 종료하세요.")
            program_security.ensure(RUNTIME_ROOT, policy)

        migration._regular(target, directory=True)
        legacy_exists = os.path.lexists(legacy)
        if legacy_exists and not migration.points_to(legacy, target):
            warnings.append("기존 공용 모델 폴더 유지: RUN.bat --migrate-models --check / --apply")
        if role == "admin":
            if not legacy_exists:
                acquire()
                if not os.path.lexists(legacy):
                    sharing._make_link(legacy, target)
            control = target / ".localai"
            if not all((control / name).is_file() for name in
                       ("registry.json", "model-mutation.lock")):
                acquire()
                _initialize_control(target)
        try:
            status = migration.connect_profile_only(home, target, legacy_store=legacy)
            if status == sharing.HOLDS_MODELS:
                private = Path(home) / ".ollama" / "models"
                if not migration.points_to(private, legacy):
                    warnings.append("개인 모델 원본 유지: RUN.bat --migrate-models --check / --apply")
            elif status not in (sharing.LINKED, sharing.ALREADY_LINKED):
                warnings.append("기본 Ollama 모델 폴더 유지/연결 실패: " + status)
        except (OSError, RuntimeError) as exc:
            # An unreadable private folder must not prevent the machine
            # setting from being corrected; it is never imported here.
            warnings.append("기본 Ollama 모델 폴더 유지: " + str(exc))

        # Configuration is independent of the optional offline import.
        result = sharing.connect_external_store(target)
        os.environ["OLLAMA_MODELS"] = str(target)
        if role == "admin":
            fixed_exe = RUNTIME_ROOT / runtime_root.OLLAMA / "ollama.exe"
            result, path_ok = _machine_configuration(target, fixed_exe, result)
            if not path_ok:
                warnings.append("공용 Ollama 시스템 PATH 교정 실패: 외부 자동 실행에 이전 환경이 사용될 수 있습니다.")
        if not result["ok"] or not result["machine_ok"]:
            warnings.append(result["message"])
        ollama.disable_login_autostart_everywhere([home])

        if start and (svc.is_installed() or svc.is_running()):
            if not svc.is_running():
                acquire()
            if not svc.ensure_running(allow_restart=False):
                warnings.append(svc.last_error or "일반 Ollama를 종료 후 다시 시작하세요.")
            else:
                situation, detail = svc.inspect_store()
                if situation not in (svc.READY, svc.NOTHING_INSTALLED):
                    warnings.append("실행 중인 Ollama와 공용 모델 목록이 일치하지 않습니다. 기존 서버를 다시 시작하세요.")
        return "\n".join(warnings)
    except (OSError, RuntimeError, ValueError) as exc:
        if strict:
            raise
        return "공용 모델 교정 미완료 (원본 유지): " + str(exc)
    finally:
        if owner is not None:
            owner.release()
