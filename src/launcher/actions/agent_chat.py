"""GUI entrypoint for the Open Interpreter automation agent.

The action owns setup choices, ChatPanel construction and UI-only callbacks.
Runtime/service lifecycle belongs to ``launcher.agent.runtime_coordinator``;
deterministic command construction stays in ``runtime_config`` and live
slash/event routing stays in ``chat_session_controller``.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
from pathlib import Path

import launcher.agent.runtime_config as runtime_config
import launcher.agent.runtime_coordinator as runtime_coordinator
import launcher.agent.setup_flow as setup_flow
from launcher import config, network_policy
from launcher.agent.chat_session_controller import ChatSessionController
from launcher.presenter.base import Presenter, RISK_HIGH


def _trace(stage: str) -> None:
    try:
        from launcher.core import lifelog
        lifelog.log("TRACE", "[agent_chat] " + stage)
    except Exception:
        pass


def _open_folder(folder: Path) -> None:
    try:
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])
    except Exception:
        pass


def _ensure_gui(p: Presenter) -> bool:
    try:
        from launcher.presenter.gui import TkPresenter
        if isinstance(p, TkPresenter):
            return True
    except Exception:
        pass
    p.warn("이 메뉴는 GUI (TkPresenter) 전용입니다.")
    p.info("터미널 모드에서는 별도 콘솔에서 실행하세요.")
    p.pause()
    return False


def _confirm_host_mode(p: Presenter) -> bool:
    p.section("호스트 직접 모드 — 위험 확인")
    p.error("호스트 PC 에 직접 접근합니다. 격리가 없습니다.")
    p.warn("모델 실수가 PC 에 직접 영향을 줄 수 있습니다.")
    return bool(
        p.confirm_dangerous(
            label="호스트 직접 모드 진입",
            description=(
                "에이전트가 호스트 PC 의 파일·명령에 직접 접근합니다.\n"
                "Open Interpreter local-ai-host 권한 프로필과 사용자 승인이 적용되지만 "
                "컨테이너 격리는 없습니다."
            ),
            risk=RISK_HIGH,
        )
    )


def _select_setup(env: Path, p: Presenter):
    profile = setup_flow.select_profile(p)
    if profile is None:
        return None

    unified = False
    try:
        from launcher.agent import entry_dialog
        unified = entry_dialog.agent_setup(env, p)
    except Exception:
        unified = False

    if unified is None:
        p.info("취소")
        return None
    if isinstance(unified, dict):
        model_selection = unified
        mode = str(unified.get("mode") or "sandbox")
    else:
        model_selection = setup_flow.select_agent_model(env, p)
        if model_selection is None:
            return None
        mode = setup_flow.select_execution_mode(p)
        if mode is None:
            return None
        setup_flow.select_internet_mode(p)

    try:
        from launcher.agent import folder_policy
        folder_policy.maybe_manage(p, env)
    except Exception:
        pass

    workspace = setup_flow.ask_workspace(p, env)
    if workspace is None:
        return None

    selected_network = network_policy.current_mode()
    if mode == "host" and selected_network is network_policy.NetworkMode.BLOCK:
        p.error("Host 차단 모드는 OS 수준 hard-egress 경계가 없어 사용할 수 없습니다.")
        p.info("샌드박스 차단 또는 WARP/Tor/직접 연결을 선택하세요.")
        p.pause()
        return None
    if mode == "host" and not _confirm_host_mode(p):
        p.info("취소 (권장: 샌드박스 모드 사용)")
        p.pause()
        return None

    return profile, Path(workspace), mode, model_selection, selected_network


def _match_installed_model(tag: str, p: Presenter) -> str | None:
    """Keep the existing model ladder, but ensure the selected tag is installed."""
    try:
        from launcher.models import model_roles
        if not hasattr(model_roles, "auto_match_installed"):
            return tag
        role_name = None
        for name, ladder in getattr(model_roles, "LADDERS", {}).items():
            if any(model == tag for model, _need in ladder):
                role_name = name
                break
        try:
            free = model_roles.detect_free_memory_gb()
        except Exception:
            free = None
        host = "127.0.0.1:" + str(getattr(config, "OLLAMA_PORT", 11434))
        matched, note = model_roles.auto_match_installed(tag, role_name, free, host=host)
        # Agent role selection is automatic, unlike an explicit Chat tag.
        # When Ollama is idle, prefer a role-compatible installed model that
        # can stay entirely on the GPU. Do not evict a loaded model merely
        # because nvidia-smi reports little remaining VRAM.
        if role_name:
            try:
                from core.gpu_memory import detect_gpu_memory
                from integrations.ollama.client import OllamaClient
                idle = not OllamaClient("http://" + host, timeout=2).loaded_models()
                if idle:
                    gpu = detect_gpu_memory()
                    present = model_roles.installed_models(host=host, timeout=2)
                    if gpu is not None and present:
                        gpu_choice = model_roles.resolve_ladder(
                            role_name, free, installed=present,
                            gpu_budget_gb=gpu.budget_gib)
                        if gpu_choice:
                            matched = next((item for item in present
                                           if item.casefold() == gpu_choice.casefold()),
                                           gpu_choice)
                            if matched != tag:
                                note = ("GPU 우선 자동 선택: " + matched +
                                        " (VRAM 안전 여유 기준)")
            except (OSError, ValueError, RuntimeError, TimeoutError):
                pass
        if matched is None:
            p.error(note or "설치된 에이전트 모델이 없습니다 — RUN.bat --manage에서 모델을 설치하세요.")
            return None
        if matched != tag:
            p.warn(note or ("설치된 " + matched + " 로 자동 전환"))
        return matched
    except Exception:
        return tag


def _approval_description(event, workspace: Path) -> str:
    data = dict(event.data or {})
    reason = data.get("reason") or event.content or "승인이 필요합니다."
    kind = data.get("kind")
    if kind == "mcp_tool_call":
        meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
        server = str(data.get("serverName") or "(서버 정보 없음)")
        title = str(meta.get("tool_title") or meta.get("tool_name") or "MCP 도구")
        description = str(meta.get("tool_description") or "")
        tool_params = meta.get("tool_params")
        if tool_params is None:
            tool_params = meta.get("tool_params_display")
        if tool_params is None:
            tool_params = {
                key: value for key, value in data.items()
                if key not in {"kind", "response_method", "question_id"}
            }
        try:
            payload = json.dumps(tool_params, ensure_ascii=False, indent=2, sort_keys=True)
        except (TypeError, ValueError):
            payload = str(tool_params)
        return (
            "외부 MCP 도구 호출 승인 요청\n\n"
            f"서버: {server}\n도구: {title}\n"
            + (f"도구 설명: {description}\n" if description else "")
            + f"사유: {reason}\n\n실제 전달 인자:\n{payload}"
        )
    if kind == "command":
        command = data.get("command") or "(명령 정보 없음)"
        cwd = data.get("cwd") or str(workspace)
        network = data.get("networkApprovalContext")
        network_text = (
            "\n외부 네트워크 권한: " + json.dumps(network, ensure_ascii=False, sort_keys=True)
            if network else ""
        )
        return "명령 실행 승인 요청\n\n명령: %s\n작업 폴더: %s\n사유: %s%s" % (
            command,
            cwd,
            reason,
            network_text,
        )
    changes = data.get("changes") or data.get("item") or "파일 변경"
    return "파일 변경 승인 요청\n\n변경: %s\n사유: %s" % (
        str(changes)[:1200],
        reason,
    )


def _launch_panel(
    env: Path,
    p: Presenter,
    *,
    profile,
    workspace: Path,
    mode: str,
    selected_network: network_policy.NetworkMode,
    model_tag: str,
    run_mem: str,
    run_cpus: str,
    command: list[str],
) -> None:
    from launcher.presenter.gui.chat_panel import ChatPanel

    main_window = getattr(p, "_window", None)
    if main_window is None:
        p.error("GUI 환경이 아닙니다.")
        return

    coordinator = runtime_coordinator.RuntimeCoordinator(
        env=env,
        profile=profile,
        workspace=workspace,
        mode=mode,
        selected_network=selected_network,
        model_tag=model_tag,
        run_mem=run_mem,
        run_cpus=run_cpus,
        command=list(command),
    )
    service = coordinator.service
    panel_holder = {"panel": None}
    service_lock = threading.Lock()

    def ui(fn) -> None:
        try:
            main_window.root.after(0, fn)
        except Exception:
            try:
                fn()
            except Exception:
                pass

    def post(level: str, text: str) -> None:
        panel = panel_holder.get("panel")
        if panel is None:
            return
        ui(lambda: panel.append_message(level, str(text)))

    def post_stream(level: str, text: str) -> None:
        panel = panel_holder.get("panel")
        if panel is not None:
            ui(lambda: panel.append_stream(level, str(text)))

    def rejected(text: str) -> None:
        panel = panel_holder.get("panel")
        if panel is not None:
            ui(lambda: panel.restore_input(text))

    def dispatch(name: str, fn) -> None:
        def worker():
            try:
                with service_lock:
                    fn()
            except Exception as exc:
                post("error", "%s 실패: %s" % (name, exc))
        threading.Thread(target=worker, daemon=True, name="agent-" + name).start()

    def restart_model(tag: str) -> bool:
        if not coordinator.restart_model(tag):
            return False
        panel = panel_holder.get("panel")
        if panel is not None and hasattr(panel, "set_current_model"):
            ui(lambda: panel.set_current_model(coordinator.model_tag))
        return True

    def reload_policy():
        result = coordinator.reload_policy()
        if result is True:
            panel = panel_holder.get("panel")
            if panel is not None:
                ui(lambda: panel.refresh_files(workspace))
        return result

    def stop_service() -> None:
        result = coordinator.stop_service()
        panel = panel_holder.get("panel")
        if result == "cancelled":
            post("system", "현재 Host turn 중단 요청 완료")
            if panel is not None:
                ui(panel.enable_send)
            return
        if panel is not None:
            ui(panel.disable_send)

    def approve(event) -> bool:
        try:
            data = dict(event.data or {})
            kind = str(data.get("kind") or "")
            if kind == "mcp_tool_call" or (
                kind == "command" and data.get("networkApprovalContext")
            ):
                confirm = getattr(p, "confirm_outbound_transfer", None)
                if not callable(confirm):
                    return False
                label = (
                    "외부 MCP 전송 승인"
                    if kind == "mcp_tool_call"
                    else "외부 네트워크 명령 승인"
                )
                return bool(confirm(label, _approval_description(event, workspace)))
            return bool(
                p.confirm_during_session(
                    label="Open Interpreter 작업 승인",
                    description=_approval_description(event, workspace),
                    risk=RISK_HIGH,
                )
            )
        except Exception:
            return False

    def on_terminated() -> None:
        panel = panel_holder.get("panel")
        if panel is not None:
            ui(panel.disable_send)

    controller = ChatSessionController(
        service,
        post=post,
        dispatch=dispatch,
        restart_model=restart_model,
        reload_policy=reload_policy,
        restart_service=coordinator.restart_service,
        new_session=coordinator.new_session,
        stop_service=stop_service,
        approval_decider=approve,
        on_terminated=on_terminated,
        post_stream=post_stream,
        on_rejected=rejected,
    )

    profile_label = getattr(profile, "label", None) or getattr(profile, "name", "에이전트")
    mode_label = "호스트 직접 (위험)" if mode == "host" else "샌드박스 (격리)"
    net_label = runtime_config.network_label(selected_network)

    def build_panel(parent):
        panel = ChatPanel(
            parent,
            title="에이전트 대화 — " + str(profile_label),
            subtitle=(
                "모드: " + mode_label + "  |  네트워크: " + net_label
                + "  |  마운트: " + str(workspace)
            ),
            workspace=workspace,
        )
        panel_holder["panel"] = panel
        panel.set_input_callback(controller.handle_input)
        panel.set_stop_callback(controller.stop)
        panel.set_restart_callback(controller.restart)
        panel.set_open_folder_callback(lambda: _open_folder(workspace))
        panel.set_status(
            "프로필: " + str(profile_label) + "\n"
            "모드: " + mode_label + "\n"
            "네트워크: " + net_label + "\n"
            "메모리: " + str(run_mem).upper() + "\n"
            "CPU: " + str(run_cpus) + " 코어"
        )
        panel.refresh_files(workspace)
        if hasattr(panel, "set_current_model"):
            panel.set_current_model(coordinator.model_tag)
        panel.disable_send()

        def close_service() -> None:
            threading.Thread(
                target=lambda: service.stop(timeout=2.0),
                daemon=True,
                name="agent-close",
            ).start()
        panel.set_close_callback(close_service)
        return panel

    panel_ready = threading.Event()
    build_error = [None]

    def build_on_main() -> None:
        try:
            main_window.host.replace(build_panel)
        except Exception as exc:
            build_error[0] = exc
        finally:
            panel_ready.set()

    try:
        main_window.root.after(0, build_on_main)
    except Exception as exc:
        p.error("대화 패널 예약 실패: " + str(exc))
        return

    if not panel_ready.wait(timeout=10.0):
        p.error("대화 패널 생성이 10초 안에 완료되지 않았습니다.")
        return
    if build_error[0] is not None:
        p.error("대화 패널 생성 실패: " + str(build_error[0]))
        return

    panel = panel_holder.get("panel")
    if panel is None:
        p.error("대화 패널을 생성하지 못했습니다.")
        return

    post("system", "에이전트를 시작합니다... (프로필: " + str(profile_label) + ")")
    post("system", "[인터넷] " + net_label)
    post(
        "system",
        "명령: /session · /resume <thread-id> · /new · /model <태그> · /folders · /reload",
    )
    if mode == "host":
        post("warn", "호스트 직접 모드 — Open Interpreter local-ai-host 권한 프로필 + 사용자 승인")

    def initial_start() -> None:
        if coordinator.start_current():
            post("system", "Open Interpreter 세션 준비 완료")
            ui(panel.enable_send)
        else:
            post("error", "에이전트 시작 실패. Docker/Ollama/Open Interpreter 상태를 확인하세요.")
            ui(panel.disable_send)

    dispatch("start", initial_start)

    poll_counter = [0]

    def poll() -> None:
        controller.poll_once(max_n=100)
        poll_counter[0] += 1
        if poll_counter[0] >= 25:
            poll_counter[0] = 0
            try:
                panel.refresh_files(workspace)
            except Exception:
                pass
        try:
            main_window.root.after(80, poll)
        except Exception:
            pass

    ui(lambda: main_window.root.after(80, poll))


def run(env, p):
    """Open the integrated Open Interpreter automation-agent panel."""
    env = Path(env)
    p.section("자동화 에이전트")
    _trace("run 진입")

    if not _ensure_gui(p):
        return

    selected = _select_setup(env, p)
    if selected is None:
        return
    profile, workspace, mode, model_selection, selected_network = selected

    model_tag = str(model_selection.get("tag") or config.MODEL_TAG)
    p.info(
        "에이전트 모델: " + model_tag
        + "  (" + str(model_selection.get("reason") or "선택") + ")"
    )

    if not runtime_coordinator.prepare_runtime(env, p, mode, selected_network):
        p.pause()
        return

    model_tag = _match_installed_model(model_tag, p)
    if not model_tag:
        p.pause()
        return

    run_mem, run_cpus = runtime_config.resolve_resource_limits(env)
    container = config.SANDBOX_CONTAINER_PREFIX + "chat_" + secrets.token_hex(4)
    command, is_host = runtime_config.build_cmd_for_mode(
        mode,
        env,
        profile,
        workspace,
        container,
        run_mem,
        run_cpus,
        model_tag=model_tag,
    )
    if command is None:
        if is_host:
            p.error("Open Interpreter (호스트) 가 설치되지 않았습니다.")
            p.info("샌드박스 모드를 사용하거나 RUN.bat --install을 다시 실행하세요.")
        else:
            p.error("에이전트 런타임 명령 조립 실패")
        p.pause()
        return

    _launch_panel(
        env,
        p,
        profile=profile,
        workspace=workspace,
        mode=mode,
        selected_network=selected_network,
        model_tag=model_tag,
        run_mem=run_mem,
        run_cpus=run_cpus,
        command=list(command),
    )
    _trace("패널 시작 완료")


__all__ = ["run"]
