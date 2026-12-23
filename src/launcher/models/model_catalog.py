# -*- coding: utf-8 -*-
"""model_catalog — 설치/관리용 모델 카탈로그 (단일 소스).

MODEL_CATALOG_v8 — 기본 5종(상/중) + 역할별 최소 대체 후보. 모델용 메모리 예산 ~20GB.

v8 정리 — 같은 구간에서 품질만 겹치던 후보를 뺐다(chat 22 -> 13, embed 2 유지).
  18GB 급(qwen3.6:27b·gemma4:26b·qwen3-coder:30b·무검열 26~27B)은 가중치 상한
  18.4GB 에 거의 붙어 실제로는 거의 적재되지 않았고, 9B 급 범용·튜닝 모델과
  e2b·Llama 경량은 바로 위·아래 후보와 역할이 겹쳤다. 이미 받아 둔 사용자는
  모델 화면의 "미등록 설치 모델" 패널에서 계속 보고 지울 수 있다(자동 삭제 없음).
  코딩 상 단계 실험 대안으로 Qwen3.8 27B UD-IQ4_XS(14.4GB) 하나를 더했다.

메모리 예산이 이 파일의 출발점이다. MEMORY_BUDGET_GB 를 넘겨 적재할 수 없는
모델은 아예 담지 않는다 — 목록에만 있으면 디스크만 먹고 사다리는 매번 그 아래로
떨어진다. 예산 안에서 역할마다 3단계(상/중/하)를 둔다(LEVELS).

크기를 두 개로 나눈다. 예전에는 하나로 뭉뚱그려서 사다리가 틀린 판단을 했다.
  size_gb : 다운로드(디스크) 크기. 설치 화면의 "몇 GB 받나" 계산용.
  run_gb  : 적재 메모리의 대략적인 예산(실제 컨텍스트·KV 캐시 따라 변동).
Gemma 4 E 계열의 effective 파라미터 수는 실제 적재 메모리가 아니다.
예를 들어 e4b-it-qat 는 Ollama GGUF 약 6.1GB이며, 저사양 5GB 로 취급하지 않는다.

tools 는 함수/도구 호출 지원 여부다. 에이전트·코딩 사다리는 이게 False 인 모델을
담을 수 없다(tests/test_model_catalog_tiers.py 가 막는다). Open Interpreter 는
도구 호출로 동작하므로, 못 부르는 모델을 골라 놓으면 그냥 멈춘 것처럼 보인다.

v6 규칙 — 카탈로그와 model_roles.TIERS 는 서로의 거울이어야 한다.
  * TIERS 가 고를 수 있는 태그는 반드시 여기에 있어야 한다.
    없으면 사다리가 "설치할 방법이 없는 모델"을 1순위로 고르고 조용히 떨어진다.
  * 여기 있는 chat 모델은 반드시 어떤 티어에든 등장해야 한다.
    없으면 사용자가 받아 놓은 디스크가 런타임에서 한 번도 선택되지 않는다.
  (kind="embed" 는 역할 사다리가 아니라 RAG 임베더용이라 이 규칙에서 빠진다.)
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Sequence, Set, Tuple

MARKER = "MODEL_CATALOG_v8"

# ── 하드웨어 예산 ──────────────────────────────────────────────────
#  이 PC 가 모델에 내줄 수 있는 최대 상주 메모리(GB).
#
#  ★ '지금 여유' 가 아니라 이 값으로 무엇을 받을지 정한다. 브라우저를 켜 둔 채
#    설치했다는 이유로 좋은 모델을 영영 못 받게 되면 안 된다.
#    실행 시점의 모델 선택만 실제 여유 메모리를 본다(model_roles.resolve_ladder).
#
#  이 값을 넘는 모델은 카탈로그에 두지 않는다. 받아도 절대 못 뜨는데 목록에만
#  있으면 디스크만 먹고 사다리는 매번 그 아래로 떨어진다.
MEMORY_BUDGET_GB = float(os.environ.get("LLM_MEMORY_BUDGET_GB", "20"))

#  KV 캐시·연산 버퍼 몫. 여유의 이만큼만 가중치에 쓴다 (model_roles._SAFETY 와 같은 값).
_SAFETY = 0.92

#  그래서 실제로 올릴 수 있는 가중치 상한은 예산 그대로가 아니라 이 값이다.
#  20GB 예산 -> 18.4GB. 19~21GB 짜리 모델은 "예산 안" 처럼 보여도 절대 안 뜬다.
MAX_MODEL_GB = MEMORY_BUDGET_GB * _SAFETY

#  예산 안에서 쓰는 3단계. 여유 메모리는 상황에 따라 오르내리므로(브라우저·Docker)
#  한 단계만 받아 두면 그 단계가 안 맞는 순간 쓸 게 없어진다.
#    상 — 다른 걸 거의 안 띄웠을 때. 이 등급이 실질적인 최고 품질이다.
#    중 — 브라우저·Docker 를 같이 쓰는 평소 상태.
#    하 — 메모리가 빠듯할 때의 최후 단계.
#  (min_gb, max_gb] 로 모델을 등급에 배정한다. 경계는 GPU 급에 맞춘다:
#  하 ≤7GB 는 8GB 카드, 중 ≤13GB 는 12~16GB 카드에 KV 캐시 여유를 남기고 올라간다.
#  (하 상한은 6GB 였다. 4비트 12B(6.7GB)가 8GB 카드에 뜨는데도 중으로 분류돼
#   7GB 로 올렸다.)
LEVELS: Tuple[Tuple[str, str, float, float], ...] = (
    ("high", "상", 13.0, MAX_MODEL_GB),
    ("mid", "중", 7.0, 13.0),
    ("low", "하", 0.0, 7.0),
)
LEVEL_KEYS = tuple(key for key, _label, _lo, _hi in LEVELS)


@dataclass(frozen=True)
class CatalogEntry:
    tag: str
    role: str                 # 역할 라벨(설치 시 표시)
    size_gb: float            # 다운로드(디스크) 크기
    desc: str
    run_gb: float = 0.0       # 상주 메모리. 0 이면 size_gb 와 같다고 본다.
    ctx_k: int = 0            # 컨텍스트 창(K 토큰), 0 = 미상
    tools: bool = True        # 함수/도구 호출 지원
    vision: bool = False      # 이미지 입력
    uncensored: bool = False  # abliteration/무검열 파인튜닝 계열
    note: str = ""            # 후보군에서 이 모델의 성격 (한 줄)
    kind: str = "chat"        # "chat" | "embed"
    group: str = "core"       # "core"(기본) | "advanced"(선택)
    recommended: bool = True  # 정적 기본 체크(메모리 감지 실패 시 폴백)
    spotlight_for: str = ""    # 특정 역할의 특화 추천 UI 표시; 기본 설치 체크와 별개

    @property
    def memory_gb(self) -> float:
        return self.run_gb if self.run_gb > 0 else self.size_gb


# ── 전체 목록 ─────────────────────────────────────────────────────
#  기본/선택 구분은 아래 _CORE_TAGS 에서 한 번만 정한다. 예전에는 각 항목의
#  group·recommended 플래그와 실제 기본 세트가 따로 놀아서, 손으로 맞춰야 했다.
_ALL: List[CatalogEntry] = [
    CatalogEntry("prutser/gemma-4-26B-A4B-it-ara-abliterated:Q4_K_S",
                 "무검열·창작 전용 (Gemma ARA)", 15.0,
                 "무검열 창작·번역 후보. Ollama 공개 페이지는 이 GGUF의 이미지 입력을 "
                 "지원한다고 표시하지 않으므로 이미지/OCR 역할에서 제외합니다. "
                 "거부율·품질 수치는 독립 재평가 전까지 보증하지 않습니다.",
                 run_gb=15.0, ctx_k=256, vision=False,
                 uncensored=True, note="무검열 · 텍스트 입력"),
    CatalogEntry("gemma4:12b", "맥락/범용 + Gemma 폴백", 7.6,
                 "맥락·범용 + 에이전트 안전 폴백. Gemma 4 12B dense, 256K·멀티모달·함수호출.",
                 run_gb=7.6, ctx_k=256, vision=True,
                 note="역할 공유"),
    CatalogEntry("qwen2.5-coder:7b", "코딩 폴백", 4.7,
                 "안전 롤백 — 메모리 부족 시 코딩. 도구 호출 지원.",
                 run_gb=4.7, ctx_k=32,
                 note="가장 가벼움"),
    CatalogEntry("huihui_ai/qwen3-abliterated:8b", "무검열 경량 폴백", 5.0,
                 "안전 롤백 — 무검열 경량(젬마 ARA가 안 뜰 때). 코드블록 형식 준수가 약해 "
                 "코드 실행 역할에는 쓰지 않는다.",
                 run_gb=5.0, ctx_k=32,
                 uncensored=True, note="가장 가벼움"),
    # ── 에이전트/범용 (Gemma 4) ──
    # QAT = 학습 중 4비트를 시뮬레이션한 체크포인트. 사후 반올림(PTQ)보다 양자화
    # 손상이 훨씬 적어 툴콜·코드블록 형식 준수가 안정적이다. Gemma 4 는 τ2-bench
    # (에이전트 도구 사용) 86.4 로 세대가 바뀌며 크게 올랐다(Gemma 3 27B 는 6.6).
    CatalogEntry("gemma4:26b-a4b-it-qat", "도구 호출 상위 (Gemma QAT)", 16.0,
                 "에이전트 최상단 — 26B-A4B QAT. MoE 활성 ~4B 라 도구 왕복이 많은 "
                 "에이전트 루프에서 dense 27B급보다 훨씬 빠르다.",
                 run_gb=16.0, ctx_k=256, vision=True,
                 group="advanced", recommended=False,
                 note="도구 호출 · QAT"),
    # ── 무검열 그룹 (번역·창작·검열 없는 범용) ──
    #  CORE 의 ARA 는 "거부율 최저" 로 뽑힌 특수 abliteration 이고, 아래는 크기별
    #  사다리를 메우는 축이다. 예전에는 15GB 와 5GB 사이가 통째로 비어 있어서,
    #  여유 8~14GB 인 PC 는 무검열 작업을 8b 로밖에 못 했다.
    # Ollama supports explicit Hugging Face GGUF tags in hf.co/owner/repo:quant form.
    # Two Gemma 4 12B uncensored GGUFs chosen by the restoration evaluation
    # (docs/MODEL_EVALUATION.md, main 400 items, 2026-12-14); their overall scores
    # were within 0.05 points. abliterix Q6_K kept the most information in
    # translation and is the middle-tier recommendation. SC117 Heretic QAT had no
    # fabricated corrections and fits an 8GB card, so it heads the low tier.
    # The earlier Q8_0 pair (abliterix, TrevorJS) left the catalogue; installed
    # copies remain manageable in the off-catalogue panel.
    CatalogEntry("hf.co/SC117/gemma-4-12B-it-heretic-QAT-GGUF:UD-Q4_K_XL",
                 "무검열 하 단계 추천 (SC117 Heretic Gemma 4 12B QAT)", 6.7,
                 "Gemma 4 12B Heretic QAT — Q4_0 GGUF(파일명은 UD-Q4_K_XL). 원문 복원 "
                 "본평가에서 근거 없는 교정이 없었고 같은 12B 중 가장 작고 빠릅니다. "
                 "8GB GPU에 올라갑니다. 외래어 오류 탐지는 약한 편입니다. 다운로드 약 6.7GB, "
                 "상주 메모리는 실행 환경·컨텍스트에 따라 달라집니다.",
                 run_gb=6.7, ctx_k=256, tools=False,
                 uncensored=True, note="하 추천 · QAT",
                 group="advanced", recommended=False),
    CatalogEntry("hf.co/mradermacher/gemma-4-12B-it-abliterix-GGUF:Q6_K",
                 "무검열 중간 추천 (abliterix Gemma 4 12B Q6_K)", 9.8,
                 "Gemma 4 12B abliterix — Q6_K GGUF. 선별 평가에서 번역 정보 보존이 가장 "
                 "높았습니다. 본평가에서 숫자·이름 오교정이 2건 있어 검수는 함께 하세요. "
                 "다운로드 약 9.8GB.",
                 run_gb=9.8, ctx_k=256, tools=False,
                 uncensored=True, note="중간 추천 · Q6_K"),
    CatalogEntry("huihui_ai/qwen3-vl-abliterated:8b", "무검열 + 이미지", 6.1,
                 "무검열 Qwen3-VL 8B — 이미지 속 글자를 검열 없이 읽고 옮긴다. "
                 "스캔본·스크린샷 번역용. 256K.",
                 run_gb=6.1, ctx_k=256, vision=True, uncensored=True, note="이미지",
                 group="advanced", recommended=False),
    # ── 코딩 ──
    CatalogEntry("devstral-small-2:24b", "에이전트 코딩 특화 (16GB급)", 15.0,
                 "다중파일·디버깅 루프·툴콜링(Apache). 384K 컨텍스트. "
                 "20GB 예산에서 코딩 상 단계 1순위.",
                 run_gb=15.0, ctx_k=384, vision=True,
                 group="advanced", recommended=False,
                 note="에이전트 코딩"),
    # Qwen 3.8 27B 의 Unsloth Dynamic(UD) imatrix IQ4_XS GGUF. 공식 qwen3.8:27b(Q4 약
    # 18GB)는 가중치 상한에 붙어 REPLACED 에 있지만, 이 양자화본은 14.4GB 라 20GB
    # 예산 상 단계에 들어온다. 파일명 Qwen3.8-27B-UD-IQ4_XS.gguf (HF 목록 기준).
    # 같은 모델이라 #17790(/v1/chat/completions 무응답, ROCm) 영향을 받을 수 있어
    # 코딩 상 단계의 마지막 대안으로만 둔다 — 자동 설치·우선 선택 대상이 아니다.
    # 이미지 입력은 mmproj 별도 파일이 필요해 vision=False, 컨텍스트는 실측 전 미상.
    CatalogEntry("hf.co/unsloth/Qwen3.8-27B-GGUF:UD-IQ4_XS",
                 "코딩 상 단계 실험 대안 (Qwen3.8 IQ4_XS)", 14.4,
                 "Qwen 3.8 27B dense, Unsloth Dynamic IQ4_XS GGUF. 도구 호출을 지원하지만 "
                 "Ollama OpenAI 호환 엔드포인트(/v1/chat/completions) 무응답 보고가 있어 "
                 "설치 후 실제 도구 호출 응답을 확인하고 쓰세요. 기본 thinking 이 켜져 있어 "
                 "응답이 느릴 수 있습니다.",
                 run_gb=14.4, ctx_k=0,
                 group="advanced", recommended=False,
                 note="실험 · IQ4_XS"),
    CatalogEntry("qwen3.5:4b-q4_K_M", "저사양 공용 폴백 (선택)", 3.3,
                 "공식 Qwen 3.5 4B Q4_K_M. 작은 모델이므로 실행 품질은 "
                 "실측이 필요합니다. 저사양 옵션이며 기본 설치에서 제외합니다.",
                 run_gb=3.8, ctx_k=256, vision=True,
                 group="advanced", recommended=False, note="하 단계 · 선택"),
    CatalogEntry("qwen2.5-coder:14b", "코딩 중간", 9.0,
                 "코딩 중간 롤백 — 10GB 급에서 코드블록·도구 호출이 안정적이라고 실측된 단계.",
                 run_gb=9.0, ctx_k=32,
                 group="advanced", recommended=False,
                 note="코딩 안정"),
    # ── 사무·문서 (스캔 문서·스크린샷 읽기) ──
    #  한국어 스캔본·표·스크린샷을 읽어야 하는 사무 작업용. Gemma 4 도 이미지를
    #  보지만, CJK 문자 OCR 은 Qwen3-VL 이 확실히 낫다.
    # The 8b-instruct tag is an official alias for 8b-instruct-q4_K_M
    # (same Ollama digest), not the default '8b' Thinking model.
    # Spotlight means discoverability,
    # not automatic download; the five-model CORE set must stay unchanged.
    CatalogEntry("qwen3-vl:8b-instruct",
                 "사무·문서 이미지/OCR 특화 추천 (Instruct)", 6.2,
                 "Qwen3-VL 8B Instruct (기본 Q4_K_M) — 스캔 문서·스크린샷의 한글 OCR, "
                 "표/이미지 구조 파악 및 UI 인식에 적합한 멀티모달 후보. "
                 "256K는 최대 지원 컨텍스트이지 8GB VRAM 적재 보장이 아닙니다. "
                 "이미지 수·컨텍스트에 따라 실행 메모리가 증가하며 "
                 "Ollama 0.12.7 이상이 필요합니다.",
                 run_gb=7.2, ctx_k=256, vision=True,
                 group="advanced", recommended=False,
                 note="OCR 우선 추천", spotlight_for="office"),
    # Previously downloaded tags remain discoverable in the installed-only panel.
    # ── 범용/추론 ──
    CatalogEntry("gpt-oss:20b", "에이전트·추론 (MoE)", 14.0,
                 "OpenAI 오픈(Apache) 21B-A3.6B MoE — 에이전트 작업 겨냥 설계라 도구 호출이 "
                 "깔끔하고 안정적. 추론 강도 low/medium/high 조절 가능.",
                 run_gb=14.0, ctx_k=128,
                 group="advanced", recommended=False,
                 note="추론 강도 조절"),
    # ── RAG 임베더 (역할 사다리가 아님) ──
    # AnythingLLM 기본 임베더는 컨테이너 내장(native) 이라 최초 1회 HuggingFace 에서
    # 받는다. 오프라인이거나 한국어 검색 품질이 아쉬우면 아래를 받고
    # config.ANYTHINGLLM_EMBEDDING_ENGINE 을 "ollama" 로 바꾼다.
    CatalogEntry("bge-m3:567m", "RAG 임베더 (한국어·다국어)", 1.2,
                 "100개 이상 언어·8K 컨텍스트 하이브리드 검색. 한국어 문서 RAG 에 권장.",
                 run_gb=1.5, ctx_k=8, tools=False, kind="embed",
                 group="advanced", recommended=False,
                 note="한국어 RAG"),
    CatalogEntry("nomic-embed-text:v1.5", "RAG 임베더 (경량 기본)", 0.3,
                 "가장 가벼운 로컬 임베더(768차원). 영문 위주면 이걸로 충분하다.",
                 run_gb=0.5, ctx_k=8, tools=False, kind="embed",
                 group="advanced", recommended=False,
                 note="가장 가벼움"),
]

# 기본 설치 5종은 3단계 사다리의 일부(상 2 + 중 3)만 선별한다.
# 저사양 하 단계는 사용자가 필요할 때만 체크한다. Core = 기본 권장 목록이다.
_CORE_TAGS = frozenset({
    # 20GB 모델 예산의 간결한 기본 다운로드 세트 (5종).
    # 상: 코딩/무검열. 중: 코딩·에이전트/문서/범용·무검열.
    # 하: 목록에는 남지만 사용자가 명시적으로 선택할 때만 설치한다.
    "devstral-small-2:24b",
    "prutser/gemma-4-26B-A4B-it-ara-abliterated:Q4_K_S",
    "qwen2.5-coder:14b",
    "gemma4:12b",
    "hf.co/mradermacher/gemma-4-12B-it-abliterix-GGUF:Q6_K",
})


def _split(entries: List[CatalogEntry]):
    core, advanced = [], []
    for entry in entries:
        if entry.tag in _CORE_TAGS:
            core.append(replace(entry, group="core", recommended=True))
        else:
            advanced.append(replace(entry, group="advanced", recommended=False))
    return core, advanced


CORE, ADVANCED = _split(_ALL)

# 과거/하위 세트 → 새 세트로 대체되어 삭제 권장.
# v8 에서 정리한 후보는 여기에 넣지 않는다. 고장 난 모델이 아니라 목록에서
# 빠졌을 뿐이라 "대체됨 — 삭제 권장" 이 아니라 "카탈로그 외" 로 보여야 한다
# (launcher/actions/model_manage.py 의 표시 구분).
REPLACED: List[str] = [
    "gemma-agent-fixed:Q3_K_M",
    "prutser/gemma-4-26B-A4B-it-ara-abliterated:Q3_K_M",  # Q4_K_S 로 대체
    "devstral-small:24b",     # Ollama 라이브러리에 없던 이름 — devstral-small-2:24b 로 정정
    "deepseek-coder-v2:16b",  # qwen2.5-coder:14b 와 같은 구간, 세대만 더 오래됨
    "qwen2.5:14b",            # gemma4:12b / gpt-oss:20b 로 대체
    "qwen3.5:27b",            # Ollama 도구 호출 결함 보고(#14493) — devstral-small-2:24b 사용
    # Qwen 3.8 공식 태그(27B/Q4 약 18GB, 비전·툴콜). 일부 Ollama 0.32.13 ROCm
    # 환경에서 OpenAI 호환 /v1/chat/completions 무응답 보고(#17790).
    "qwen3.8:27b",            # devstral-small-2:24b / gpt-oss:20b 사용
    # 아래는 20GB 예산에서 가중치 상한(18.4GB)을 넘어 절대 적재되지 않는다.
    # 목록에 두면 디스크만 먹고 사다리는 매번 그 아래로 떨어진다.
    "gemma4:31b",
    "prutser/gemma-4-26B-A4B-it-ara-abliterated:Q5_K_M",
    "huihui_ai/qwen3-coder-abliterated:30b",
    "qwen3-vl:32b",
]


def all_entries() -> List[CatalogEntry]:
    return list(CORE) + list(ADVANCED)


def chat_entries() -> List[CatalogEntry]:
    return [e for e in all_entries() if e.kind == "chat"]


def by_tag() -> Dict[str, CatalogEntry]:
    return {e.tag: e for e in all_entries()}


def core_tags() -> List[str]:
    return [e.tag for e in CORE]


def catalog_tags() -> Set[str]:
    return {e.tag for e in all_entries()}


def memory_gb(tag: str) -> Optional[float]:
    """태그의 상주 메모리(GB). 카탈로그에 없으면 None."""
    entry = by_tag().get(tag)
    return entry.memory_gb if entry else None


def install_pairs() -> List[Tuple[str, str]]:
    """설치기용 (역할라벨, 태그) — core 세트(중복 제거)."""
    seen: Set[str] = set()
    out: List[Tuple[str, str]] = []
    for e in CORE:
        if e.tag not in seen:
            seen.add(e.tag)
            out.append((e.role, e.tag))
    return out


def replaced_tags() -> List[str]:
    return list(REPLACED)


# ── 메모리 적응형 기본 선택 ────────────────────────────────────────
#  예전에는 recommended 플래그 하나로 기본 체크를 정해서, 여유 8GB 짜리 PC 도
#  50GB 를 받아 놓고 정작 그 PC 의 사다리가 원하는 저사양 단계는 하나도 받지
#  않았다. 이제 감지된 여유 메모리로 역할마다 "지금 돌아가는 최상단 + 한 단계
#  아래 안전망"을 골라 준다.
def level_of(tag_or_gb) -> Optional[str]:
    """모델(또는 GB 수치)이 속한 메모리 등급. 가중치 상한을 넘으면 None."""
    if isinstance(tag_or_gb, str):
        gb = memory_gb(tag_or_gb)
    else:
        gb = float(tag_or_gb)
    if gb is None:
        return None
    for key, _label, lo, hi in LEVELS:
        if lo < gb <= hi:
            return key
    return None


def level_label(key: str) -> str:
    for k, label, _lo, _hi in LEVELS:
        if k == key:
            return label
    return key


def level_range(key: str) -> str:
    """등급의 실행 메모리 범위를 화면용 글로('7~13GB'). 경계는 LEVELS 하나만 본다."""
    for k, _label, lo, hi in LEVELS:
        if k == key:
            if lo <= 0:
                return "%gGB 이하" % hi
            return "%gGB 초과" % lo if hi >= MAX_MODEL_GB else "%g~%gGB" % (lo, hi)
    return ""


def by_level() -> Dict[str, List[CatalogEntry]]:
    """등급 -> 그 등급의 카탈로그 항목(무거운 것부터)."""
    out: Dict[str, List[CatalogEntry]] = {k: [] for k in LEVEL_KEYS}
    for entry in chat_entries():
        key = level_of(entry.tag)
        if key:
            out[key].append(entry)
    for rows in out.values():
        rows.sort(key=lambda e: -e.memory_gb)
    return out


def plan_by_level(budget_gb: Optional[float] = None,
                  tiers: Optional[Dict[str, Sequence[dict]]] = None,
                  ) -> Dict[str, List[str]]:
    """Select the lean, shared high/mid defaults that fit the configured budget.

    The full three-tier ladders remain available for manual selection. Low
    models are NEVER selected by default, even on an 8GB machine: an empty
    recommended set is preferable to silently downloading a model the user
    explicitly excluded from default installation.
    """
    budget = MEMORY_BUDGET_GB if budget_gb is None else float(budget_gb)
    ceiling = budget * _SAFETY
    if tiers is None:
        from . import model_roles as _mr
        tiers = _mr.TIERS
    out: Dict[str, List[str]] = {k: [] for k in LEVEL_KEYS}
    table = by_tag()
    primaries = {tier["primary"] for group in tiers.values() for tier in group}
    for tag in sorted(_CORE_TAGS):
        entry = table.get(tag)
        if entry is None or tag not in primaries or entry.memory_gb > ceiling:
            continue
        key = level_of(tag)
        if key in ("high", "mid"):
            out[key].append(tag)
    for key in out:
        out[key].sort(key=lambda tag: -table[tag].memory_gb)
    return out


def recommended_for(budget_gb: Optional[float],
                    ladders: Optional[Dict[str, Sequence[Tuple[str, float]]]] = None,
                    ) -> Set[str]:
    """Default installation = curated shared high/mid models only.

    Explicitly installed low-tier models stay installed; this controls only
    the new install recommendation. A too-small budget can return an empty set.
    """
    if budget_gb is None:
        return set(_CORE_TAGS)
    ceiling = float(budget_gb) * _SAFETY
    if ladders is not None:
        reachable = {tag for rungs in ladders.values() for tag, _need in rungs}
        return {tag for tag in _CORE_TAGS if tag in reachable
                and (memory_gb(tag) or float("inf")) <= ceiling}
    return {tag for tags in plan_by_level(budget_gb).values() for tag in tags}


# ── 설치 여부 대조 ────────────────────────────────────────────────
#  카탈로그에는 대소문자가 섞인 벤더 태그가 있다
#  (prutser/...:Q4_K_S, huihui_ai/Qwen3.6-abliterated:27b).
#  Ollama 가 돌려주는 이름과 대소문자만 달라도 그대로 비교하면 "미설치" 로 보고
#  15GB 짜리를 다시 받는다. 대조는 항상 아래 함수를 거친다.
def find_installed(tag: str, installed) -> Optional[str]:
    """installed 안에서 tag 와 같은 모델을 찾아 '설치된 실제 이름'을 돌려준다."""
    if not tag or not installed:
        return None
    if tag in installed:
        return tag
    wanted = tag.lower()
    for name in installed:
        if str(name).lower() == wanted:
            return name
    return None


def is_installed(tag: str, installed) -> bool:
    return find_installed(tag, installed) is not None


def canonicalize_installed(installed) -> Set[str]:
    """설치 목록을 카탈로그 표기로 정규화한다.

    Ollama 가 돌려준 이름이 카탈로그 태그와 대소문자만 다르면 카탈로그 쪽 철자로
    바꿔 담는다. 그래야 이후의 평범한 `tag in installed` 비교가 전부 맞는다.
    카탈로그에 없는 이름은 그대로 둔다(사용자가 직접 받은 모델).
    """
    known = {t.lower(): t for t in catalog_tags()}
    return {known.get(str(name).lower(), str(name)) for name in (installed or ())}


def download_gb(tags) -> float:
    """받을 태그들의 디스크 합계(GB)."""
    table = by_tag()
    return sum(table[t].size_gb for t in tags if t in table)


__all__ = [
    "CatalogEntry", "CORE", "ADVANCED", "REPLACED", "MARKER",
    "all_entries", "chat_entries", "by_tag", "core_tags", "catalog_tags",
    "memory_gb", "install_pairs", "replaced_tags", "recommended_for", "download_gb",
    "find_installed", "is_installed", "canonicalize_installed",
    "MEMORY_BUDGET_GB", "MAX_MODEL_GB", "LEVELS", "LEVEL_KEYS",
    "level_of", "level_label", "level_range", "by_level", "plan_by_level",
]
