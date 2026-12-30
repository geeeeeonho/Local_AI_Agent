from __future__ import annotations


PRIVACY_CLAUSE = (
    "\\n\\n[개인정보·외부 전송 보호 — 반드시 준수]\\n"
    "외부 전송은 사용자가 요청한 목적·대상·범위 안에서만 수행하십시오. 사용자가 특정 파일·내용을 "
    "특정 외부 서비스·저장소·수신자에게 게시·업로드·전송하라고 명시적으로 요청한 경우, "
    "그 작업 자체를 개인정보라는 이유만으로 일괄 거부하지 마십시오. 요청된 파일과 필요한 내용만 사용하고, "
    "무관한 파일·대화·개인정보는 포함하지 마십시오.\\n"
    "비밀번호, API 키·토큰, 인증 쿠키·세션, 개인 키, 복구 코드 등 인증 비밀은 외부로 전송하지 마십시오. "
    "사용자가 요청하더라도 전송하지 말고 안전한 대안을 제시하십시오.\\n"
    "주민등록·여권 등 정부 발급 식별번호, 결제·금융정보, 주소·전화번호·이메일 등 개인 식별정보가 포함된 "
    "콘텐츠를 외부로 보내야 하는 경우에는 대상 서비스·수신자, 전송할 구체적 내용, 목적을 사용자에게 알리고 "
    "명시적인 확인을 받은 뒤에만 진행하십시오.\\n"
    "일반적인 프로젝트 코드·문서·파일명·로컬 경로 자체를 비밀정보로 간주하지 마십시오. 다만 외부 요청에 "
    "로컬 경로를 불필요하게 포함하지 말고, 로컬 파일 내용을 외부 검색어·URL·일반 API 쿼리에 넣지 마십시오. "
    "검색에는 공개 정보만 사용하십시오.\\n"
    "요청의 대상·범위·수신자가 모호하면 전송 전에 질문하십시오. 외부 전송을 하지 않고 로컬에서 처리할 수 있으면 "
    "로컬 처리를 우선하십시오."
)


NATIVE_TOOL_GUIDANCE = (
    "\n\n[Open Interpreter 도구 사용]\n"
    "파일 탐색·수정, 명령 실행, 코드 실행과 검증은 Open Interpreter가 제공하는 기본 도구를 "
    "우선 사용하십시오. 존재하지 않는 전역 Python 함수나 별도 사전 도구를 가정하지 마십시오.\n"
    "현재 정보가 필요한 인터넷 검색은 `local_search` MCP 서버의 `search` 도구를 사용하고, "
    "검색 결과의 공개 웹페이지 본문이 필요하면 `fetch_page`를 사용하십시오. 이 검색 경로는 "
    "Local_AI_Agent의 로컬 SearXNG를 사용합니다. 검색어에는 개인정보, 로컬 파일 내용, 비밀값, "
    "식별 가능한 로컬 경로를 포함하지 마십시오."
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
