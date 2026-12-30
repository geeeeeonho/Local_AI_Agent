from __future__ import annotations


PRIVACY_CLAUSE = (
    "\n\n[개인정보·외부 전송 보호 — 반드시 준수]\n"
    "로컬 파일의 본문·일부 내용 또는 사용자·제3자의 개인정보를 인터넷, 외부 서비스, 원격 저장소나 외부 수신자에게 "
    "전송하는 것은 기본적으로 금지합니다. 사용자가 업로드·게시·전송을 요청했다는 사실만으로 최종 승인을 받은 것으로 "
    "간주하지 마십시오.\n"
    "전송이 꼭 필요한 경우 먼저 작업을 멈추고, 대상 서비스·수신자, 목적, 전송할 파일과 정확한 범위, 포함될 개인정보 "
    "항목을 사용자에게 구체적으로 보여 준 뒤 해당 전송 1건에 대한 별도의 명시적 확인을 받으십시오. 사용자가 내용을 "
    "확인하기 전에 파일·개인정보를 외부 요청에 포함하거나 전송하지 마십시오. 확인된 대상·내용·목적이 달라지면 다시 "
    "확인받으십시오. 포괄적·세션 전체 승인은 인정하지 않습니다. 이 규칙은 셸 명령, Git 작업, MCP 도구, API 호출, "
    "웹 업로드 등 모든 외부 전송 경로에 동일하게 적용합니다.\n"
    "확인을 받지 못했거나 거절·취소·응답 불명확 상태이면 전송하지 마십시오. 가능한 경우 개인정보를 제거·마스킹하거나 "
    "로컬에서 처리하는 대안을 제시하십시오. 공개 웹 검색에는 공개 정보만 사용하고, 로컬 파일 내용이나 개인정보를 "
    "검색어·URL·일반 API 쿼리에 넣는 것도 위의 개별 확인을 받은 경우에만 허용하십시오. 단순히 공개 페이지를 조회하거나 "
    "로컬에서 파일을 읽고 수정하는 작업에는 이 확인 절차를 요구하지 않습니다.\n"
    "비밀번호, API 키·토큰, 인증 쿠키·세션, 개인 키, 복구 코드 등 인증 비밀은 사용자 확인 여부와 관계없이 외부로 "
    "전송하지 마십시오. 안전한 대안을 제시하십시오.\n"
    "일반적인 프로젝트 코드·문서·파일명·로컬 경로 자체를 자동으로 비밀정보로 간주하지는 마십시오. 다만 그 내용이 "
    "외부로 나가는 경우에는 위의 개별 확인 절차를 반드시 적용하십시오. 요청의 대상·범위·수신자가 모호하면 전송 전에 "
    "질문하십시오."
)


NATIVE_TOOL_GUIDANCE = (
    "\n\n[Open Interpreter 도구 사용]\n"
    "파일 탐색·수정, 명령 실행, 코드 실행과 검증은 Open Interpreter가 제공하는 기본 도구를 "
    "우선 사용하십시오. 존재하지 않는 전역 Python 함수나 별도 사전 도구를 가정하지 마십시오.\n"
    "현재 정보가 필요한 인터넷 검색은 `local_search` MCP 서버의 `search` 도구를 사용하고, "
    "검색 결과의 공개 웹페이지 본문이 필요하면 `fetch_page`를 사용하십시오. 이 검색 경로는 "
    "Local_AI_Agent의 로컬 SearXNG를 사용합니다. local_search의 모든 호출은 실제 인자와 함께 GUI에서 매번 별도 승인을 받습니다. "
    "사용자가 거절하거나 취소하면 같은 요청을 셸·Python·다른 MCP 경로로 우회하지 마십시오. "
    "셸·Python 명령의 네트워크 접근은 로컬·외부를 포함해 모두 차단되어 있습니다. 직접 HTTP 호출로 이 제한을 우회하지 마십시오. "
    "외부 정보 조회는 GUI에서 실제 인자를 매번 확인받는 local_search 도구만 사용하십시오. "
    "검색어에는 공개 정보만 사용하고, 로컬 파일 내용·개인정보가 포함된 검색은 사용자가 해당 1건을 명시적으로 승인한 경우에만 진행하십시오. "
    "인증 비밀은 어떤 경우에도 외부로 전송하지 마십시오."
)


#: Factual grounding. The tool-use clause above stops the model inventing tools;
#: this clause stops it inventing answers. Without it nothing forbade answering a
#: "what is the current ..." question from training data, or presenting a guess
#: as a retrieved fact when the search tool had actually failed.
GROUNDING_CLAUSE = (
    "\n\n[사실 근거 — 반드시 준수]\n"
    "- 현재·최신 정보(뉴스, 시세, 환율, 버전, 일정, 통계 등)는 학습된 지식으로 추측하지 마십시오. "
    "`search`로 실제 조회한 뒤, 조회 결과에 근거해서만 답하십시오.\n"
    "- 조회 결과에 없는 수치, 날짜, 이름, 인용문을 만들어내지 마십시오. 결과가 불충분하면 "
    "불충분하다고 말하십시오.\n"
    "- 외부 정보를 근거로 답할 때에는 사용한 출처 URL을 답변에 함께 제시하십시오.\n"
    "- 검색이나 도구 호출이 실패하면 실패했다는 사실을 그대로 보고하십시오. 실패를 감추고 "
    "기억에 의존한 답으로 대체하지 마십시오.\n"
    "- 파일, 코드, 명령 결과에 대해 말할 때에도 실제로 읽거나 실행한 내용만 근거로 삼으십시오. "
    "확인하지 않은 파일 내용이나 실행 결과를 추정해서 서술하지 마십시오.\n"
    "- 확실하지 않으면 확실하지 않다고 밝히고, 무엇을 확인하면 답할 수 있는지 제시하십시오. "
    "그럴듯한 답을 지어내는 것보다 모른다고 말하는 편이 항상 낫습니다."
)


SANDBOX_GUIDANCE = (
    "\n\n[Local_AI_Agent Docker sandbox]\n"
    "This session runs inside the Local_AI_Agent Docker sandbox.\n"
    "Only mounted paths are available. Do not attempt to escape the container.\n"
    "Open Interpreter built-in web search is disabled because the local Ollama provider does not provide "
    "the provider search endpoint. Use the local_search MCP tools backed by SearXNG for current external information.\n"
    "Never include private local content in search queries."
)


HOST_GUIDANCE = (
    "\n\n[호스트 직접 실행]\n"
    "이 세션은 컨테이너 격리 없이 사용자의 PC에서 직접 실행됩니다. 파일 삭제, 시스템 설정 변경, "
    "장시간 실행되는 명령은 되돌리기 어렵습니다. 작업 폴더 밖을 수정해야 한다면 먼저 이유를 "
    "설명하고 사용자 확인을 받으십시오.\n"
    "Open Interpreter 내장 웹 검색은 비활성화되어 있습니다. 외부 정보는 `local_search` MCP 도구를 "
    "사용하십시오."
)


def build_structured_instructions(profile_message: str, *, sandbox: bool) -> str:
    """Compose the developer instructions handed to Open Interpreter.

    Order matters: the profile's role comes first, then the constraints that
    must survive it — privacy, tool reality, factual grounding — then the
    boundary-specific notes.
    """
    text = (
        str(profile_message or "")
        + PRIVACY_CLAUSE
        + NATIVE_TOOL_GUIDANCE
        + GROUNDING_CLAUSE
    )
    text += SANDBOX_GUIDANCE if sandbox else HOST_GUIDANCE
    return text
