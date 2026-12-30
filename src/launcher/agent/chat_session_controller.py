"""Live session control for the GUI automation agent.

The controller owns serialized AgentService calls, slash commands, session
resume, controlled model/policy restarts, stop/restart actions and event
routing. UI construction stays in ``launcher.actions.agent_chat``.
"""
from __future__ import annotations

import json

from dataclasses import replace
from typing import Callable

from ..privacy_policy import blocked_outbound_reason
from .events import AgentEvent, AgentEventType

PostFn = Callable[[str, str], None]
DispatchFn = Callable[[str, Callable[[], None]], None]
BoolCallback = Callable[[], bool | None]
ModelCallback = Callable[[str], bool | None]
ApprovalCallback = Callable[[AgentEvent], bool]

#: Events that carry a fragment of a longer text, and the level each is shown at.
_STREAM_LEVELS = {
    AgentEventType.TEXT_DELTA: "stdout",
    AgentEventType.REASONING: "info",
    AgentEventType.TOOL_PROGRESS: "system",
}


def _stream_key(event: AgentEvent):
    """Which running text a fragment belongs to; None for whole messages."""
    if event.type not in _STREAM_LEVELS:
        return None
    return event.type, str((event.data or {}).get("itemId") or "")


def _merge_fragments(events: list[AgentEvent]) -> list[AgentEvent]:
    """Join neighbouring fragments of one text: one update per poll, not per token."""
    merged: list[AgentEvent] = []
    for event in events:
        key = _stream_key(event)
        if key is not None and merged and _stream_key(merged[-1]) == key:
            merged[-1] = replace(merged[-1], content=merged[-1].content + event.content)
        else:
            merged.append(event)
    return merged


class ChatSessionController:
    def __init__(
        self,
        service,
        *,
        post: PostFn,
        dispatch: DispatchFn,
        restart_model: ModelCallback | None = None,
        reload_policy: BoolCallback | None = None,
        restart_service: BoolCallback | None = None,
        new_session: BoolCallback | None = None,
        stop_service: Callable[[], None] | None = None,
        approval_decider: ApprovalCallback | None = None,
        on_terminated: Callable[[], None] | None = None,
        post_stream: PostFn | None = None,
        on_rejected: Callable[[str], None] | None = None,
    ) -> None:
        self.service = service
        self._post = post
        self._dispatch = dispatch
        self._restart_model = restart_model
        self._reload_policy = reload_policy
        self._restart_service = restart_service
        self._new_session = new_session
        self._stop_service = stop_service
        self._approval_decider = approval_decider
        self._on_terminated = on_terminated
        self._post_stream = post_stream or post
        self._on_rejected = on_rejected
        self._streaming = None

    def _run(self, name: str, fn: Callable[[], None]) -> None:
        self._dispatch(name, fn)

    def _policy_summary(self) -> str:
        try:
            from . import folder_policy

            allowed = folder_policy.list_allowed()
            denied = folder_policy.list_denied()
            lines = ["[허용]"] + (["  " + item for item in allowed] if allowed else ["  (없음)"])
            lines += ["[금지]"] + (["  " + item for item in denied] if denied else ["  (없음)"])
            lines += ["마운트 예정 " + str(len(folder_policy.mounts_for())) + "개 · 변경 반영: /reload"]
            return "\n".join(lines)
        except Exception as exc:
            return "정책 조회 실패: " + str(exc)

    def handle_slash(self, text: str) -> bool:
        raw = (text or "").strip()
        if not raw.startswith("/"):
            return False

        parts = raw.split(None, 1)
        command = parts[0].lower()
        arg = parts[1].strip().strip('"').strip("'") if len(parts) > 1 else ""

        if command in ("/help", "/?", "/명령"):
            self._post(
                "system",
                "폴더 명령: /folders 목록 · /allow <경로> · /deny <경로> · "
                "/unallow <경로> · /undeny <경로> · /reload 변경반영 · "
                "/model <태그> 모델변경 · /session 세션ID · /resume <세션ID> · /new 새대화",
            )
            return True

        if command == "/session":
            session_id = self.service.session_id()
            if session_id:
                self._post("system", "현재 세션: " + str(session_id))
            else:
                self._post("system", "현재 backend는 구조화 세션 ID를 제공하지 않습니다.")
            return True

        if command == "/resume":
            if not arg:
                self._post("system", "사용법: /resume <thread-id>")
                return True
            if self.service.resume(arg):
                self._post("system", "세션 이어가기 완료: " + str(self.service.session_id() or arg))
            else:
                self._post("warn", "세션 이어가기 실패: " + arg)
            return True

        if command in ("/new", "/새대화"):
            if self._new_session is None:
                self._post("warn", "새 대화 시작 기능을 사용할 수 없습니다.")
                return True

            def new_session() -> None:
                result = self._new_session()
                self._post("system" if result else "error", "새 대화를 시작했습니다." if result else "새 대화 시작 실패")

            self._run("new", new_session)
            return True

        if command in ("/model", "/모델"):
            if not arg:
                self._post("system", "사용법: /model <태그>  예: /model qwen2.5-coder:7b")
                return True
            if self._restart_model is None:
                self._post("error", "모델 변경 기능을 사용할 수 없습니다.")
                return True

            def restart_model() -> None:
                result = self._restart_model(arg)
                if result:
                    self._post("system", "모델 변경 완료: " + arg)
                else:
                    self._post("error", "모델 변경 실패: " + arg)

            self._run("model", restart_model)
            return True

        if command in ("/reload", "/적용", "/remount"):
            if self._reload_policy is None:
                self._post("error", "폴더 정책 재적용 기능을 사용할 수 없습니다.")
                return True

            def reload_policy() -> None:
                result = self._reload_policy()
                if result is True:
                    self._post("system", "폴더 정책 반영 완료")
                elif result is False:
                    self._post("system", "폴더 정책 변경 없음 — 재기동하지 않습니다.")
                else:
                    self._post("error", "폴더 정책 반영 실패")

            self._run("reload", reload_policy)
            return True

        try:
            from . import folder_policy
        except Exception:
            self._post("error", "folder_policy 를 불러올 수 없습니다")
            return True

        if command in ("/folders", "/폴더", "/list"):
            self._post("system", self._policy_summary())
            return True

        if command in ("/allow", "/허용"):
            if not arg:
                self._post("warn", "사용법: /allow <폴더경로>")
                return True
            result = folder_policy.add_allowed(arg)
            self._post(
                "system",
                {
                    "ok": "허용 추가됨: " + arg + "  (반영: /reload)",
                    "exists": "이미 허용에 있음",
                    "denied": "금지 목록과 충돌 - 추가 불가",
                    "fail": "저장 실패",
                }.get(result, str(result)),
            )
            return True

        if command in ("/deny", "/금지"):
            if not arg:
                self._post("warn", "사용법: /deny <폴더경로>")
                return True
            result = folder_policy.add_denied(arg)
            self._post(
                "system",
                {
                    "ok": "금지 추가됨: " + arg + "  (반영: /reload)",
                    "exists": "이미 금지에 있음",
                    "fail": "저장 실패",
                }.get(result, str(result)),
            )
            return True

        if command in ("/unallow", "/허용해제"):
            if not arg:
                self._post("warn", "사용법: /unallow <폴더경로>")
                return True
            self._post(
                "system",
                "허용 제거됨: " + arg + "  (반영: /reload)"
                if folder_policy.remove_allowed(arg)
                else "저장 실패",
            )
            return True

        if command in ("/undeny", "/금지해제"):
            if not arg:
                self._post("warn", "사용법: /undeny <폴더경로>")
                return True
            self._post(
                "system",
                "금지 제거됨: " + arg + "  (반영: /reload)"
                if folder_policy.remove_denied(arg)
                else "저장 실패",
            )
            return True

        self._post("warn", "알 수 없는 명령: " + command + "  (/help)")
        return True

    def handle_input(self, text: str) -> None:
        if self.handle_slash(text):
            return

        def send() -> None:
            if not self.service.send(text):
                notice = "에이전트가 실행 중이 아니거나 현재 turn이 처리 중입니다"
                if self._on_rejected is not None:
                    notice += " — 보내지 못한 글은 입력창에 되돌려 놓았습니다"
                    self._on_rejected(text)
                self._post("warn", notice)

        self._run("send", send)

    def stop(self) -> None:
        def stop_service() -> None:
            if self._stop_service is not None:
                self._stop_service()
                return
            if self.service.cancel():
                self._post("system", "현재 turn 중단 요청 완료")
                return
            self.service.stop(timeout=2.0)

        self._run("stop", stop_service)

    def restart(self) -> None:
        if self._restart_service is None:
            self._post("error", "재시작 기능을 사용할 수 없습니다.")
            return

        def restart_service() -> None:
            ok = self._restart_service()
            self._post("system" if ok else "error", "에이전트 재시작 완료" if ok else "재시작 실패 — Docker/Ollama 상태를 확인하세요.")

        self._run("restart", restart_service)

    @staticmethod
    def _mcp_approval_prompt(event: AgentEvent) -> str:
        data = dict(event.data or {})
        meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
        server = str(data.get("serverName") or "(서버 정보 없음)")
        title = str(meta.get("tool_title") or meta.get("tool_name") or "MCP 도구")
        description = str(meta.get("tool_description") or "")
        tool_params = meta.get("tool_params")
        if tool_params is None:
            tool_params = meta.get("tool_params_display")
        if tool_params is None:
            tool_params = data.get("questions") or data.get("requestedSchema") or {}
        try:
            payload = json.dumps(tool_params, ensure_ascii=False, indent=2, sort_keys=True)
        except (TypeError, ValueError):
            payload = str(tool_params)
        return (
            "외부 MCP 도구 호출 승인 요청\n\n"
            f"서버: {server}\n도구: {title}\n"
            + (f"도구 설명: {description}\n" if description else "")
            + f"요청 설명: {event.content}\n\n실제 전달 인자:\n{payload}"
        )

    def _handle_approval(self, event: AgentEvent) -> None:
        if event.request_id is None:
            return
        data = dict(event.data or {})
        kind = str(data.get("kind") or "")

        # Shell/Python network egress is disabled in both execution profiles.
        # Never let a command-level approval turn into a network bypass.
        if kind == "command" and data.get("networkApprovalContext") is not None:
            if self.service.approve(event.request_id, "decline"):
                self._post(
                    "warn",
                    "명령 실행의 외부 네트워크 권한은 차단했습니다. 외부 조회는 GUI 승인이 적용되는 local_search 도구를 사용하세요.",
                )
            else:
                self._post("error", "외부 네트워크 명령 거절 응답을 전송하지 못했습니다.")
            return

        # Permission escalation can grant broader filesystem/network access.
        # These permissions are managed by Local_AI_Agent and are never granted
        # by a model-initiated approval request.
        if kind == "permission_escalation":
            if self.service.deny_permission_request(event.request_id):
                self._post("warn", "추가 네트워크·파일 권한 요청을 거절했습니다.")
            else:
                self._post("error", "권한 거절 응답 전송 실패")
            return

        if kind == "unsupported_mcp_elicitation":
            if self.service.resolve_mcp_tool_approval(event.request_id, False):
                self._post("warn", "지원되지 않는 MCP 입력 요청을 안전을 위해 거절했습니다.")
            else:
                self._post("error", "MCP 입력 요청 거절 응답 전송 실패")
            return

        if kind == "mcp_tool_call":
            meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
            if not meta and isinstance(data.get("meta"), dict):
                meta = data["meta"]

            payload = meta.get("tool_params")
            if payload is None:
                payload = meta.get("tool_params_display")
            # Legacy requestUserInput prompts expose only a confirmation
            # question, not the actual tool arguments. Never treat that text as
            # proof that the outbound payload is visible to the user.
            has_visible_arguments = payload is not None
            if not has_visible_arguments:
                question_id = data.get("question_id")
                if self.service.resolve_mcp_tool_approval(event.request_id, False, question_id):
                    self._post("warn", "실제 전달 인자를 확인할 수 없어 외부 도구 요청을 거절했습니다.")
                else:
                    self._post("error", "전달 인자 확인 불가 요청의 거절 응답 전송 실패")
                return

            outbound_text = json.dumps(
                {
                    "tool_params": payload,
                    "tool_params_display": meta.get("tool_params_display"),
                },
                ensure_ascii=False,
                default=str,
            )
            blocked_reason = blocked_outbound_reason(outbound_text)
            if blocked_reason and (
                "secret" in blocked_reason.lower()
                or "credential" in blocked_reason.lower()
            ):
                question_id = data.get("question_id")
                if self.service.resolve_mcp_tool_approval(event.request_id, False, question_id):
                    self._post("warn", "인증 비밀이 포함된 외부 도구 요청은 사용자 승인과 관계없이 차단했습니다.")
                else:
                    self._post("error", "인증 비밀 포함 요청의 차단 응답 전송 실패")
                return

            accepted = False
            if self._approval_decider is not None:
                try:
                    decision_event = AgentEvent(
                        event.type,
                        self._mcp_approval_prompt(event),
                        event.source_level,
                        request_id=event.request_id,
                        data=event.data,
                    )
                    accepted = bool(self._approval_decider(decision_event))
                except Exception:
                    accepted = False
            question_id = data.get("question_id")
            if self.service.resolve_mcp_tool_approval(event.request_id, accepted, question_id):
                self._post("system" if accepted else "warn",
                           "외부 도구 호출 1회 승인" if accepted else "외부 도구 호출 거절")
            else:
                self._post("error", "외부 도구 승인 응답 전송 실패")
            return

        accepted = False
        if self._approval_decider is not None:
            try:
                accepted = bool(self._approval_decider(event))
            except Exception:
                accepted = False
        decision = "accept" if accepted else "decline"
        if self.service.approve(event.request_id, decision):
            self._post("system" if accepted else "warn",
                       "작업 승인" if accepted else "작업 거절")
        else:
            self._post("error", "승인 응답 전송 실패")

    def _handle_fragment(self, event: AgentEvent, key) -> None:
        # Two answers in a row have no whole message between them to break the line.
        previous = self._streaming
        new_text = previous is not None and previous != key and previous[0] is key[0]
        self._streaming = key
        self._post_stream(_STREAM_LEVELS[event.type],
                          ("\n" if new_text else "") + event.content)

    def handle_event(self, event: AgentEvent) -> None:
        key = _stream_key(event)
        if key is not None:
            self._handle_fragment(event, key)
            return
        self._streaming = None
        if event.type is AgentEventType.APPROVAL_REQUIRED:
            self._handle_approval(event)
        elif event.type is AgentEventType.TERMINATED:
            self._post("terminated", event.content)
            if self._on_terminated is not None:
                self._on_terminated()
        elif event.type in (
            AgentEventType.TOOL_STARTED,
            AgentEventType.TOOL_COMPLETED,
            AgentEventType.FILE_CHANGED,
            AgentEventType.SESSION_STARTED,
            AgentEventType.STARTED,
            AgentEventType.STATUS,
        ):
            self._post("system", event.content)
        elif event.type in (AgentEventType.ERROR, AgentEventType.TURN_FAILED):
            self._post("error", event.content)
        elif event.type is AgentEventType.WARNING:
            self._post("warn", event.content)
        else:
            self._post(event.source_level or event.type.value, event.content)

    def poll_once(self, max_n: int = 100) -> int:
        try:
            events = self.service.poll_events(max_n=max_n)
        except Exception:
            return 0
        count = 0
        for event in _merge_fragments(events):
            try:
                self.handle_event(event)
            except Exception as exc:
                self._post("error", "이벤트 처리 실패 (%s): %s" % (event.type.value, exc))
            count += 1
        return count


__all__ = ["ChatSessionController"]
