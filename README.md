# Bizinfo Agent (`bizinfo-agent`)

중소·벤처기업 대상 정부지원사업 공고(공공데이터포털 기업마당 API)를 무인으로 수집·필터링하고, **Google Gemini API** 기반 2단계 선별·자가검증을 거쳐 HTML 이메일 브리핑(AI 선별 공고 + 신규 등록 공고 전체 목록)과 **로컬 매칭용 Markdown(`.md`) 리포트**를 매일 자동 발송하는 서버리스 AI 에이전트 파이프라인입니다.

---

## ⚡ 빠른 실행 (API 키 없이 30초 데모)

외부 API 키(`BIZINFO_API_KEY`, `GEMINI_API_KEY`, `GMAIL_APP_PASSWORD`) 없이도 내장된 실제 공고 샘플(`samples/sample_notices.json`)과 Mock AI 모드로 전체 파이프라인을 즉시 체험할 수 있습니다.

> **권장 환경:** Python 3.11+ / Git 2.30+ (SHA-256 저장소 호환)

```bash
# 1. 저장소 복제 및 가상환경 생성
git clone https://github.com/<사용자명>/bizinfo-agent-public.git
cd bizinfo-agent-public
python -m venv .venv
source .venv/bin/activate        # Windows (PowerShell): .\.venv\Scripts\Activate.ps1

# 2. 의존성 설치
pip install -r cloud_agent/requirements.txt

# 3. 오프라인 데모 실행 (API 호출 없음 · tmp/ 폴더에 HTML & .md 생성)
python -m cloud_agent.main --dry-run --demo

# 4. 전체 단위 테스트 실행 (Mock 기반, 비용 0원)
pytest tests/ -v
```

실행 완료 후 `tmp/briefing_YYYY-MM-DD.html` 파일을 브라우저로 열면 **상단 AI 선별 공고 브리핑**과 **하단 신규 등록 공고 전체 목록 표**를 바로 확인할 수 있습니다.

---

## 1. 프로젝트 개요

### 기획 의도 및 2-Zone 보안 분리 아키텍처 (`AGENTS.md` 준수)

매일 신규 등록되는 중소기업 지원사업 공고를 수작업으로 탐색하는 비효율을 제거하면서도, 컨설팅 대상 기업(약 30개사)의 민감정보(PII)가 외부 클라우드나 AI 모델에 유출되지 않도록 물리적·논리적 경계를 분리해 설계했습니다.

* **Zone 1 (`cloud_agent/`, 본 프로젝트 완료 범위):**
  * 공개된 지원사업 공고 데이터만 수집·분석·요약하여 매일 이메일 브리핑과 `.md` 첨부파일을 발송하는 **완전 무인 클라우드 파이프라인**입니다.
  * 고객사 실명, 원본 엑셀(`*.xlsx`), 매핑 테이블(`mapping_key.json`) 등 민감정보를 일절 참조하거나 저장소에 포함하지 않습니다(Zero-PII).
* **Zone 2 (별도 로컬 프로젝트로 분리 추진):**
  * Zone 1이 매일 전달하는 `.md` 브리핑 파일과 로컬 PC에서 익명화(`CLIENT_XXX`)한 고객사 프로필을 교차 매칭한 뒤 실명으로 복원하는 영역입니다. 본 저장소와 분리된 독립 프로젝트(`SPEC.md` 기반)로 추진합니다.

### 핵심 설계 원칙

* **서버리스 & 비용 통제:** 별도 상시 서버 없이 GitHub Actions(`daily_agent.yml`)로 운영하며, LLM 호출 전 API 서버 단 기간·건수 필터링과 Python 코드 1차 필터링을 우선 수행합니다.
* **데이터 보안 및 장애 즉시 감지(Fail-Fast):** Gemini API 유료 티어(Pay-as-you-go) 연동으로 입력 데이터 학습 제외 약관을 적용하며, HTTP/API 인증 오류 발생 시 조용히 성공 처리되지 않도록 예외를 전파(`raise`)합니다.
* **크로스 플랫폼 및 무비용 CI 검증:** 모든 파일 경로는 `pathlib.Path`, 입출력은 `encoding="utf-8"`을 준수하며(Windows 개발 → Ubuntu 실행), 모든 단위 테스트는 외부 API 호출 없이 Mock 데이터로 실행됩니다.

### 최종 디렉터리 구조

```text
bizinfo-agent/
├── .github/workflows/
│   ├── ci_test.yml           # PR 및 수동 실행 자동 QA (민감파일 검사, Ruff, pytest)
│   └── daily_agent.yml       # 일일 스케줄(Cron) 및 수동 실행(workflow_dispatch) 파이프라인
├── cloud_agent/
│   ├── __init__.py
│   ├── main.py               # Phase 3: 전체 파이프라인 통합 CLI 진입점 (--demo / --dry-run 지원)
│   ├── fetcher.py            # Phase 1: 공공데이터포털 API 조회, seen_ids 중복 제거 및 1차 필터링
│   ├── parser.py             # Phase 1: PDF/HWPX 첨부파일 텍스트 추출 및 안전 절삭
│   ├── analyzer.py           # Phase 2: Gemini API 2단계 배치 선별 및 자가검증
│   ├── mailer.py             # Phase 2: HTML 브리핑(신규 전체 목록 포함) · .md 생성 및 Gmail 발송
│   ├── filter_config.yaml    # 1차 코드 필터링(지역·제외 키워드·마감일) 및 파싱 상한 설정
│   ├── prompt_config.yaml    # Gemini 모델·배치·안전상한·프롬프트 설정
│   └── requirements.txt      # Python 의존성 패키지 목록
├── data/
│   └── seen_ids.json         # 처리 완료 공고 ID 상태 저장소 (Actions 실행 시 자동 커밋)
├── samples/
│   └── sample_notices.json   # --demo 오프라인 실행용 실제 공고 샘플 데이터 (6건)
├── tests/
│   ├── test_phase1.py        # Phase 1 단위 테스트 (API 파라미터, 예외 전파, 필터링, 파싱)
│   ├── test_phase2.py        # Phase 2 단위 테스트 (배치 선별, 자가검증, 신규 목록 메일 렌더링)
│   └── test_phase3.py        # Phase 3 단위 테스트 (CLI 옵션, --demo 모드, 전체 오케스트레이션)
├── .env.example              # 환경변수 설정 템플릿
├── AGENTS.md                 # 개발·보안·테스트 절대 규칙서
├── SPEC.md                   # 후속 Zone 2 독립 프로젝트 요구사항 명세서
└── pytest.ini                # pytest pythonpath 설정
```

---

## 2. 주요 기능

### 1) 공고 수집 최적화 및 1차 코드 필터링 (`cloud_agent/fetcher.py`)

* **공공데이터포털(`data.go.kr`) 서버 단 필터링:** 필수 환경변수 `BIZINFO_API_URL`과 `BIZINFO_API_KEY`를 사용하며, 한국 표준시(KST) 기준 최근 14일(`startDate`, `endDate`, `%Y-%m-%d`) 및 최대 조회 건수(`numOfRows`, 기본 500건)를 파라미터로 전달해 초기 실행 시간과 네트워크 부하를 최소화합니다.
* **중복 방지 및 Fail-Fast 예외 처리:** `data/seen_ids.json`과 대조해 신규 공고(`pblancId`)만 추출하며, HTTP 401/500 등 API 장애 발생 시 빈 리스트를 반환하지 않고 예외를 그대로 전파해 GitHub Actions가 실패로 즉시 감지하도록 합니다.
* **규칙 기반 1차 필터링:** `filter_config.yaml` 기준으로 포함 지역(`regions.include`), 제외 키워드(`keywords.exclude`), 최소 잔여 접수일(`min_days_remaining`)을 LLM 호출 전에 사전 차단합니다.

### 2) 첨부파일 텍스트 추출 (`cloud_agent/parser.py`)

* `pymupdf`(PDF) 및 `python-hwpx`(HWPX)를 사용해 단일 또는 복수(`@` 구분) 첨부파일 URL에서 본문 텍스트를 추출합니다.
* `max_text_chars`(기본 15,000자) 초과 시 안전하게 절삭하며, 다운로드·파싱 오류 시 전체 파이프라인을 중단하지 않고 경고 로그 기록 후 빈 문자열(`""`)을 반환합니다.

### 3) 2단계 Gemini AI 선별 및 자가검증 (`cloud_agent/analyzer.py`)

* **Structured Outputs 적용:** `google-genai` SDK와 Pydantic 스키마(`BatchTriageResponse`, `ReflectionResult`)를 결합해 JSON 파싱 오류를 원천 차단하고, 호출별 입력·출력 토큰 소모량을 로깅합니다.
* **1차 배치 선별 → 2차 자가검증:** `batch_size` 단위로 유망 후보를 1차 분류한 뒤, 통과 공고에 한해 본문과 첨부파일 텍스트를 대조하여 지원제외 대상·마감 임박·핵심 자격요건을 재검증합니다(최대 2회 루프 하드캡 적용).
* **무비용 검증(`mock_mode=True`):** API 키 호출 없이 결정론적 샘플 결과를 반환해 CI 및 `--demo` 오프라인 실행을 비용 0원으로 수행합니다.

### 4) 이메일 브리핑 및 Markdown 리포트 생성 (`cloud_agent/mailer.py`)

* **이중 구성 HTML 브리핑:**
  * **상단:** AI 2차 검증을 통과한 핵심 추천 공고 상세 브리핑(요약, 지원조건, 마감일, 원문 링크)
  * **하단:** 금회 신규 등록된 **전체 공고 목록 표**(`✅ 선별` / `제외` 배지, 공고명 링크, 주관기관, 접수기간)를 포함하여 AI 누락 여부를 한눈에 교차 검증할 수 있습니다.
* **누락 방지 발송 정책:** 신규 공고 자체가 0건일 때만 조기 종료하며, AI 최종 선별 공고가 0건이더라도 신규 등록 공고가 1건 이상이면 전체 신규 목록 표를 담아 브리핑을 발송합니다.
* **Zone 2 연계 첨부파일:** 로컬 Notebook 업로드에 최적화된 구조화 Markdown(`.md`) 파일을 생성하여 Gmail SMTP(`smtp.gmail.com:465`, SSL)로 첨부 발송합니다(`dry_run=True` 시 `tmp/` 폴더에 미리보기 저장).

---

## 3. 실행환경 설명

### 1) 시스템 요구사항 및 패키지 설치

* **Python:** 3.11 이상 권장
* **Git:** 2.42 이상 권장 (SHA-256 해시 포맷 저장소 호환)

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r cloud_agent\requirements.txt
pip install ruff
```

```bash
# Ubuntu / macOS (Bash)
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r cloud_agent/requirements.txt
pip install ruff
```

### 2) 환경변수 및 GitHub Secrets 설정

실제 API 연동 및 이메일 발송 시 `.env.example`을 `.env`로 복사해 값을 채우거나, GitHub Repository Secrets(`Settings > Secrets and variables > Actions`)에 등록합니다. (`--dry-run --demo` 실행 시에는 설정 불필요)

| 환경변수명 | 용도 | 필수 여부 | 비고 |
| :--- | :--- | :--- | :--- |
| `BIZINFO_API_URL` | 공공데이터포털 지원사업 API 엔드포인트 URL | 필수 | 미설정 시 `ValueError` 발생 |
| `BIZINFO_API_KEY` | 공공데이터포털 인증키 (`serviceKey`, Decoding 키) | 필수 | - |
| `GEMINI_API_KEY` | Google Gemini API 키 | 필수 | Paid Tier 연결 및 예산 알림 권장 |
| `GMAIL_USER` | 발송 전용 Gmail 계정 주소 | 필수 | 메인 업무 계정 보호를 위해 부계정 권장 |
| `GMAIL_APP_PASSWORD` | Gmail 2단계 인증 **16자리 앱 비밀번호** | 필수 | 일반 계정 비밀번호 사용 불가 |
| `RECIPIENT_EMAIL` | 브리핑 수신자 이메일 (복수 시 `,` 구분) | 필수 | - |
| `LOOKBACK_DAYS` | 조회할 최근 일수 (기본값: `14`) | 선택 | CLI `--days` 옵션으로 재정의 가능 |
| `BIZINFO_MAX_ROWS` | API 1회 최대 조회 건수 (기본값: `500`) | 선택 | CLI `--max-rows` 옵션으로 재정의 가능 |

---

## 4. 구동 명령어

### 1) 오프라인 데모 실행 (API 키 불필요, 비용 0원)

`samples/sample_notices.json`을 입력으로 사용하고 Mock AI로 분석해 `tmp/` 폴더에 결과물을 생성합니다. (`data/seen_ids.json`은 변경하지 않음)

```bash
python -m cloud_agent.main --dry-run --demo
```

### 2) 전체 단위 테스트 및 코드 린트 (Mock 기반, 비용 0원)

```bash
# 전체 단위 테스트 실행 (Phase 1 ~ 3)
pytest tests/ -v

# GitHub Actions CI 동일 기준 린트 검사
ruff check . --select E9,F63,F7,F82
ruff check cloud_agent tests --select E,F,W,I,B,SIM
```

### 3) 실전 API 연동 드라이런 (실제 메일 발송 없이 `tmp/` 미리보기 생성)

```bash
# 최근 14일, 최대 500건 기준 실전 API 조회 + AI 분석 + 로컬 미리보기
python -m cloud_agent.main --dry-run --days 14 --max-rows 500
```

실행 후 `tmp/briefing_YYYY-MM-DD.html` 및 `tmp/notebook_briefing_YYYY-MM-DD.md` 파일이 생성됩니다.

### 4) 실전 파이프라인 실행 (수집 → 분석 → 실제 메일 발송)

```bash
python -m cloud_agent.main --days 14 --max-rows 500
```

### 5) GitHub Actions 자동 및 수동 실행

* **자동 실행:** `.github/workflows/daily_agent.yml`의 Cron 스케줄에 따라 매일 자동 실행 후 `data/seen_ids.json` 자동 커밋
* **수동 실행:** GitHub 저장소 **Actions → Daily Bizinfo Agent → Run workflow** 클릭

---

## 5. 핵심 프롬프트

본 프로젝트는 **요구사항 분석·설계(Gemini Neon)** → **구현·테스트(Google Antigravity)** → **런타임 분석(Gemini API)**의 전 주기 AI 워크플로우로 구축되었습니다. 아래는 Antigravity에 전달한 단계별 핵심 구현 프롬프트입니다.

### 1) Phase 1: 공고 수집, 코드 필터링 및 첨부파일 파싱

```text
AGENTS.md의 모든 규칙(Zone 1 보안, pathlib/utf-8 사용, Mock 기반 단위 테스트 필수)을 준수하여 Phase 1을 구현해 줘.
1. cloud_agent/requirements.txt: requests, pyyaml, pymupdf, python-hwpx, pytest 포함
2. cloud_agent/filter_config.yaml: 지역 포함(regions.include), 제외 키워드(keywords.exclude), 최소 잔여일(min_days_remaining), 최대 파싱 글자 수(max_text_chars: 15000) 템플릿 작성
3. cloud_agent/fetcher.py: 오픈 API 조회, data/seen_ids.json 중복 제거, filter_config.yaml 기준 1차 코드 필터링 구현
4. cloud_agent/parser.py: PDF/HWPX 텍스트 추출 및 안전 절삭, 파싱 실패 시 예외 로깅 후 빈 문자열 반환
5. tests/test_phase1.py: Mock 데이터 기반 전체 단위 테스트 작성
```

### 2) Phase 2: 2단계 Gemini AI 선별·자가검증 및 브리핑 발송

```text
AGENTS.md 규칙을 준수하여 Phase 2를 구현해 줘.
1. cloud_agent/requirements.txt: google-genai, pydantic 추가
2. cloud_agent/prompt_config.yaml: 비식별 일반 조건 기반 1차 배치 선별(batch_size: 10) 및 2차 자가검증 프롬프트, 토큰·루프 안전 상한 설정
3. cloud_agent/analyzer.py: google-genai Structured Outputs(Pydantic) 기반 2단계 분석, 토큰 로깅, 무비용 mock_mode=True 지원
4. cloud_agent/mailer.py: HTML 브리핑 및 Zone 2용 .md 생성, Gmail SSL(465) 발송 및 dry_run=True(tmp/ 저장) 지원
5. tests/test_phase2.py: API/SMTP 호출 없는 Mock 단위 테스트 작성
```

### 3) Phase 3 및 고도화: API 쿼리 최적화, 신규 전체 목록 및 오프라인 데모

```text
AGENTS.md 규칙을 준수하여 아래 고도화 기능을 구현해 줘.
1. cloud_agent/fetcher.py: KST 기준 최근 14일 startDate/endDate(%Y-%m-%d)와 numOfRows(기본 500) 파라미터 적용. HTTP 오류 시 빈 리스트 반환 대신 예외를 raise하여 Actions가 실패로 감지하도록 수정.
2. cloud_agent/mailer.py: HTML 본문 하단 및 .md 부록에 '신규 등록 공고 전체 목록 표(선별/제외 배지, 원문 링크, 주관기관, 접수기간)' 추가. AI 선별 0건이어도 신규 공고가 1건 이상이면 메일 발송.
3. cloud_agent/main.py: --days, --max-rows CLI 옵션과 함께 외부 API 호출 없이 samples/sample_notices.json과 Mock AI로 동작하는 --demo 옵션 추가.
4. tests/: API 파라미터 전달, HTTP 예외 전파, 신규 공고 표 렌더링, 0건 선별 시 발송 및 --dry-run --demo 오프라인 실행에 대한 Mock 단위 테스트 보강.
```

---

## 6. 문제 해결 과정 (Troubleshooting)

실전 배포 및 운영 검증 과정에서 발생한 4가지 핵심 기술 이슈와 근본 해결 내역입니다.

| 구분 | 발생 이슈 (증상) | 근본 원인 | 해결 조치 |
| :--- | :--- | :--- | :--- |
| **Git / CI** | GitHub Actions 체크아웃 단계에서 `mismatched algorithms: client sha1; server sha256` 및 `couldn't find remote ref` 오류 발생 | 저장소가 SHA-256 해시 알고리즘으로 초기화되었으나 `actions/checkout` 기본 설정이 SHA-1 shallow clone을 시도 | 워크플로우에 `GIT_DEFAULT_HASH: sha256`, `ref: ${{ github.ref_name }}`, `fetch-depth: 0` 명시적 적용 |
| **API 인증 & 장애 감지** | `401 Client Error: Unauthorized` 발생에도 GitHub Actions 일일 실행이 녹색(성공)으로 종료 | `fetcher.py`가 기업마당 기본 URL·파라미터(`crtfcKey`)로 요청을 보내고, 예외 발생 시 빈 리스트(`[]`)를 반환해 `main.py`가 '신규 0건'으로 오인 | `BIZINFO_API_URL` 필수 환경변수화, `data.go.kr` 규격(`serviceKey`) 통일, HTTP 오류 시 예외 `raise` 전파로 Fail-Fast 구현 |
| **성능 및 토큰 최적화** | 최초 실행 시 과거 전체 공고를 끝까지 순회하여 실행 시간과 LLM 토큰이 과도하게 소모 | 조회 기간 및 건수 제한 없이 전체 페이지를 순회하는 구조 | KST 기준 최근 14일 `startDate`/`endDate` 및 `numOfRows` 서버 단 필터링 파라미터 도입 |
| **메일 발송 보안** | 무인 환경에서 Gmail SMTP 로그인 시 보안 정책 제약 발생 | Google의 일반 계정 비밀번호 기반 외부 앱 직접 로그인 정책 폐지 | 발송 전용 Gmail 부계정 생성 후 2단계 인증 활성화 및 **16자리 앱 비밀번호** 발급·Secrets 등록 |