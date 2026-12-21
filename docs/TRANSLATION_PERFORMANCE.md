# 번역 성능과 품질 검증

자동 용어 검토는 일반 생성으로 시작한다. 모델이 `uncertain`을 반환하고 예문이 있을 때만 한 번 더 추론한다. 수동 고급 검토와 정밀 본문 번역은 계속 추론을 요청할 수 있다. 모델이 추론 한도에 연속해서 도달하면 기존 보호 설정이 적용된다.

용어마다 `keep` 또는 근거가 있는 `change`가 있어야 검토 완료로 기록한다. 형식 오류와 누락은 `failed`, 판단 유보는 `uncertain`, 고정 용어와 이전 검토 재사용은 `skipped`, 사후 검토 개수 제한으로 보류한 항목은 `deferred`로 관리한다. 검토가 끝나지 않은 항목은 화면에 개수로 표시한다.

## 실모델 비교 방법

Ollama가 실행 중인 PC에서 저장소 루트를 열고 PowerShell로 실행한다. 결과와 번역문은 임시 경로에 별도로 쓴다. 같은 모델 태그, 양자화, 하드웨어, 문서, 언어쌍을 사용하고 첫 적재와 재실행을 구분한다. 서버 전역 설정과 모델 적재 상태는 자동으로 변경하지 않는다.

```powershell
$model = Read-Host "Ollama에 설치된 모델명과 태그"
$run = Join-Path $env:TEMP ("LocalAI-review-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $run | Out-Null
Push-Location src
try {
    python -m tools.benchmark_translation --model $model --review-matrix --report "$run/review.json"
    python -m tools.benchmark_translation --model $model --pre-review --out "$run/text" --report "$run/translation.json"
    Write-Output $run
} finally {
    Pop-Location
}
```

- `--review-matrix`는 같은 영한 예문 5개를 조건마다 한 개씩 보낸다. 추가 추론 예산 4096, 0, 512, 1024, 2048과 선별 추론의 여섯 조건이다. 응답 계약은 모두 동일하다. 4096 조건은 이전 버전 전체의 재현이 아니다. 첫 조건은 모델 적재 비용을 포함할 수 있으므로 `load_duration`을 함께 확인한다.
- `correct`는 예시 정답과의 문자열 일치 건수다. 번역 문맥상 가능한 다른 표기, 화자 말투, 누락과 환각은 원문과 결과 파일을 함께 읽고 평가한다. 본문 벤치마크는 사전 검토와 문서 번역을 실행하며 화면에서 이어지는 자동 사후 교정은 포함하지 않는다.
- 기존 버전과 수정 버전의 문서 보고서를 비교하려면 `src`에서 `python -m tools.benchmark_translation --compare before.json after.json`을 실행한다. 이전 보고서에 없는 지표는 비교 출력에서 0으로 표시되므로 해당 항목은 비교에서 제외한다.

## 지표 해석

단계별 `calls`는 논리 호출, `attempts`는 클라이언트 시도, `http_requests`는 Ollama 옵션 호환 재요청까지 포함한 HTTP 요청이다. `seconds`는 클라이언트 호출 경과 초이며 서버 재시도 대기와 입출력까지 포함하는 파일 전체 시간과 다르다. Ollama의 `*_duration`은 나노초다. `eval_count`는 서버가 보고한 생성 토큰 수다. `thinking_chars`와 `answer_chars`는 스트림의 문자 수다. 종료 통계를 받지 못한 요청에서는 토큰 수가 누락될 수 있다.

본문과 후속 복구는 한 파일에서 구간당 최대 10회, 파일당 최대 `max(12, 4 × 구간 수)`의 구간 요청을 공유한다. 계획, 요약, 용어 검토는 별도로 계측한다. 초기 설정은 실모델 측정 후 조정할 수 있다. 별도 수동 수정은 새 작업으로 시작한다. 기존 버전과 체크포인트 키가 달라진 설정은 처음부터 번역할 수 있다.

## 모의 장애 재현

`src`에서 `python -m pytest -q tests/test_translation_adaptive.py tests/test_translation_speed.py tests/test_translation_dataset.py`로 재현한다. 20개 구간에 항상 빈 JSON을 반환하고 추론 검수를 끈 경우, 기존 main 9c73d25의 본문 요청은 98회였고 변경 후 26회였다. 두 경우 모두 20개 전부 원문 유지로 표시했다. 이 수치는 형식 장애에 한정되며 실제 번역 시간 단축률을 나타내지 않는다.
