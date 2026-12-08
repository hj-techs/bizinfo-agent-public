"""End-to-end daily orchestration pipeline for Bizinfo Agent (Zone 1)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from cloud_agent import analyzer, fetcher, mailer, parser

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE_NOTICES_PATH = (
    Path(__file__).resolve().parent.parent / "samples" / "sample_notices.json"
)


def load_demo_notices(
    sample_path: Path = DEFAULT_SAMPLE_NOTICES_PATH,
) -> list[dict[str, Any]]:
    """Load offline demo notices from a local JSON file using UTF-8 encoding."""
    path = Path(sample_path)
    if not path.exists():
        raise FileNotFoundError(f"Demo sample file not found: {path}")

    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        return fetcher.parse_bizinfo_json(payload)
    raise ValueError(f"Invalid demo sample JSON structure in {path}")


def _extract_notice_id(notice: dict[str, Any]) -> str:
    """Extract normalized announcement identifier from a notice dictionary."""
    return str(notice.get("pblancId") or notice.get("itemId") or "").strip()


def _extract_attachment_field(notice: dict[str, Any], *keys: str) -> str:
    """Return '@'-joined string value for the first non-empty attachment field."""
    for key in keys:
        value = notice.get(key)
        if isinstance(value, (list, tuple)):
            parts = [str(item).strip() for item in value if str(item).strip()]
            if parts:
                return "@".join(parts)
        elif value is not None:
            cleaned = str(value).strip()
            if cleaned:
                return cleaned
    return ""


def build_mock_notices(reference_date: date | None = None) -> list[dict[str, Any]]:
    """Build deterministic mock Bizinfo notices for offline --mock runs."""
    today = reference_date or date.today()
    open_start = (today - timedelta(days=5)).strftime("%Y%m%d")
    open_end = (today + timedelta(days=14)).strftime("%Y%m%d")
    soon_end = (today + timedelta(days=1)).strftime("%Y%m%d")

    return [
        {
            "pblancId": "MOCK_PBLN_001",
            "pblancNm": "2026년 중소·벤처기업 AI 기술사업화 지원사업",
            "jrsdInsttNm": "중소벤처기업부",
            "trgetNm": "국내 중소·벤처기업",
            "reqstBeginEndDe": f"{open_start} ~ {open_end}",
            "bsnsSumryCn": "AI 솔루션 개발 및 기술사업화 자금 최대 3억원 지원",
            "pblancUrl": "https://www.bizinfo.go.kr/web/lay1/bbs/S1T122C128/AS/74/view.do?pblancId=MOCK_PBLN_001",
            "fileNm": "2026_AI_기술사업화_공고문.pdf",
            "flpthNm": "https://www.bizinfo.go.kr/cmm/fms/getImageFile.do?atchFileId=MOCK_PBLN_001",
        },
        {
            "pblancId": "MOCK_PBLN_002",
            "pblancNm": "[서울] 유망 중소기업 글로벌 수출 바우처 지원",
            "jrsdInsttNm": "서울특별시",
            "trgetNm": "서울 소재 중소기업",
            "reqstBeginEndDe": f"{open_start} ~ {open_end}",
            "bsnsSumryCn": "해외 마케팅, 인증, 전시회 참가 바우처 지원",
            "pblancUrl": "https://www.bizinfo.go.kr/web/lay1/bbs/S1T122C128/AS/74/view.do?pblancId=MOCK_PBLN_002",
            "fileNm": "서울_수출바우처_안내.hwpx",
            "flpthNm": "https://www.bizinfo.go.kr/cmm/fms/getImageFile.do?atchFileId=MOCK_PBLN_002",
        },
        {
            "pblancId": "MOCK_PBLN_003",
            "pblancNm": "[서울] 소상공인 전통시장 디지털 전환 지원",
            "jrsdInsttNm": "서울특별시",
            "trgetNm": "소상공인 및 전통시장 점포",
            "reqstBeginEndDe": f"{open_start} ~ {open_end}",
            "bsnsSumryCn": "영세 점포 키오스크 및 스마트 상점 보급",
            "pblancUrl": "https://www.bizinfo.go.kr/web/lay1/bbs/S1T122C128/AS/74/view.do?pblancId=MOCK_PBLN_003",
        },
        {
            "pblancId": "MOCK_PBLN_004",
            "pblancNm": "[부산] 부산 해양바이오 스타트업 육성사업",
            "jrsdInsttNm": "부산광역시",
            "trgetNm": "부산 소재 기업",
            "reqstBeginEndDe": f"{open_start} ~ {open_end}",
            "bsnsSumryCn": "부산 지역 해양바이오 R&D 지원",
            "pblancUrl": "https://www.bizinfo.go.kr/web/lay1/bbs/S1T122C128/AS/74/view.do?pblancId=MOCK_PBLN_004",
        },
        {
            "pblancId": "MOCK_PBLN_005",
            "pblancNm": "[경기] 마감 임박 제조혁신 바우처 지원",
            "jrsdInsttNm": "경기도",
            "trgetNm": "경기도 제조 중소기업",
            "reqstBeginEndDe": f"{open_start} ~ {soon_end}",
            "bsnsSumryCn": "공정 개선 및 시제품 제작 지원",
            "pblancUrl": "https://www.bizinfo.go.kr/web/lay1/bbs/S1T122C128/AS/74/view.do?pblancId=MOCK_PBLN_005",
        },
    ]


def _extract_attachments_for_notices(
    notices: list[dict[str, Any]],
    max_chars: int,
    mock_mode: bool,
    skip_download: bool = False,
) -> dict[str, str]:
    """Extract attachment text per notice with strict per-notice error isolation."""
    attachment_texts: dict[str, str] = {}

    for notice in notices:
        notice_id = _extract_notice_id(notice)
        if not notice_id:
            continue

        if skip_download:
            attachment_texts[notice_id] = ""
            continue

        if mock_mode:
            title = str(notice.get("pblancNm") or notice.get("title") or "")
            summary = str(notice.get("bsnsSumryCn") or "")
            attachment_texts[notice_id] = (
                f"[MOCK 첨부파일 본문] 공고명: {title}\n"
                f"핵심 요약: {summary}\n"
                "지원 제외: 소상공인/예비창업자 전용 아님, "
                "일반 중소·벤처기업 신청 가능."
            )
            continue

        file_url = _extract_attachment_field(
            notice,
            "flpthNm",
            "printFlpthNm",
            "fileUrls",
        )
        if not file_url:
            attachment_texts[notice_id] = ""
            continue

        file_name = _extract_attachment_field(
            notice,
            "fileNm",
            "printFileNm",
            "fileNames",
        )
        try:
            attachment_texts[notice_id] = parser.parse_attachment_from_url(
                url=file_url,
                max_chars=max_chars,
                filename_hint=file_name or None,
            )
        except Exception as exc:
            logger.warning(
                "Attachment parsing failed for notice %s: %s",
                notice_id,
                exc,
            )
            attachment_texts[notice_id] = ""

    return attachment_texts


def _persist_seen_ids(
    seen_ids_path: Path,
    existing_ids: set[str],
    processed_ids: set[str],
    dry_run: bool,
) -> bool:
    """Merge and save processed notice IDs unless running in dry_run mode."""
    if dry_run:
        logger.info(
            "Dry-run mode enabled; skipping update to %s (processed=%d).",
            seen_ids_path,
            len(processed_ids),
        )
        return False

    if not processed_ids:
        return False

    merged_ids = existing_ids | processed_ids
    fetcher.save_seen_ids(seen_ids_path, merged_ids)
    logger.info(
        "Updated %s: added=%d, total=%d.",
        seen_ids_path,
        len(merged_ids) - len(existing_ids),
        len(merged_ids),
    )
    return True


def run_pipeline(
    *,
    dry_run: bool = False,
    mock_mode: bool = False,
    demo_mode: bool = False,
    config_path: Path | None = None,
    prompt_config_path: Path | None = None,
    seen_ids_path: Path | None = None,
    sample_notices_path: Path | None = None,
    output_dir: Path | None = None,
    today: date | None = None,
    lookback_days: int | None = None,
    max_rows: int | None = None,
) -> dict[str, Any]:
    """Execute the full Zone 1 daily announcement briefing pipeline."""
    effective_dry_run = dry_run or demo_mode
    effective_mock_ai = mock_mode or demo_mode

    resolved_config_path = config_path or fetcher.DEFAULT_CONFIG_PATH
    resolved_prompt_path = prompt_config_path or analyzer.DEFAULT_PROMPT_CONFIG_PATH
    resolved_output_dir = output_dir or mailer.DEFAULT_TMP_DIR
    if seen_ids_path is not None:
        resolved_seen_path = seen_ids_path
    elif demo_mode:
        resolved_seen_path = resolved_output_dir / "seen_ids.json"
    else:
        resolved_seen_path = fetcher.DEFAULT_SEEN_IDS_PATH

    ref_date = today or date.today()
    config = fetcher.load_filter_config(resolved_config_path)
    seen_ids = fetcher.load_seen_ids(resolved_seen_path)

    # 1. Fetch notices and extract unseen notices
    if demo_mode:
        resolved_sample_path = sample_notices_path or DEFAULT_SAMPLE_NOTICES_PATH
        raw_notices = load_demo_notices(resolved_sample_path)
        logger.info(
            "Loaded %d demo notices from %s.",
            len(raw_notices),
            resolved_sample_path,
        )
    elif mock_mode:
        raw_notices = build_mock_notices(ref_date)
        logger.info("Loaded %d mock notices.", len(raw_notices))
    else:
        raw_notices = fetcher.fetch_bizinfo_notices(
            lookback_days=lookback_days,
            max_rows=max_rows,
            today=today,
        )
        logger.info("Fetched %d notices from Bizinfo API.", len(raw_notices))

    new_notices = fetcher.filter_new_notices(raw_notices, seen_ids)
    if not new_notices:
        logger.info("신규 공고가 0건이므로 LLM 호출 및 메일 발송 없이 정상 종료합니다.")
        return {
            "fetched_count": len(raw_notices),
            "new_count": 0,
            "filtered_count": 0,
            "selected_count": 0,
            "mail_result": None,
            "seen_ids_updated": False,
            "early_exit_reason": "no_new_notices",
        }

    processed_ids = {
        notice_id
        for notice in new_notices
        if (notice_id := _extract_notice_id(notice))
    }

    filtered_notices = fetcher.apply_code_filters(
        new_notices,
        config,
        today=ref_date,
    )
    logger.info(
        "Code filter summary: new=%d -> passed=%d",
        len(new_notices),
        len(filtered_notices),
    )

    if not filtered_notices:
        logger.info(
            "1차 코드 필터링 통과 공고가 0건이므로 LLM 호출을 생략하고 "
            "신규 등록 공고 전체 목록 브리핑만 발송합니다."
        )
        mail_result = mailer.send_or_preview_briefing(
            [],
            dry_run=effective_dry_run,
            output_dir=resolved_output_dir,
            report_date=ref_date,
            new_announcements=new_notices,
        )
        seen_updated = _persist_seen_ids(
            seen_ids_path=resolved_seen_path,
            existing_ids=seen_ids,
            processed_ids=processed_ids,
            dry_run=effective_dry_run,
        )
        return {
            "fetched_count": len(raw_notices),
            "new_count": len(new_notices),
            "filtered_count": 0,
            "selected_count": 0,
            "mail_result": mail_result,
            "seen_ids_updated": seen_updated,
            "early_exit_reason": "no_filtered_notices",
        }

    # 2. Extract attachments for notices passing code filters
    max_text_chars = int(config.get("max_text_chars", parser.DEFAULT_MAX_TEXT_CHARS))
    attachment_texts = _extract_attachments_for_notices(
        filtered_notices,
        max_chars=max_text_chars,
        mock_mode=mock_mode,
        skip_download=demo_mode,
    )

    # 3. Two-stage Gemini analysis (Batch Triage -> Self-Reflection)
    ai_analyzer = analyzer.Analyzer(
        prompt_config_path=resolved_prompt_path,
        filter_config_path=resolved_config_path,
        mock_mode=effective_mock_ai,
    )
    selected_notices = ai_analyzer.analyze_notices(
        filtered_notices,
        attachment_texts=attachment_texts,
        today=ref_date,
    )
    logger.info(
        "Analysis complete: selected=%d, api_calls=%d, total_tokens=%d",
        len(selected_notices),
        ai_analyzer.usage.api_calls,
        ai_analyzer.usage.total_tokens,
    )

    # 4. Send email briefing or save dry-run previews (with full new_notices list)
    mail_result = mailer.send_or_preview_briefing(
        selected_notices,
        dry_run=effective_dry_run,
        output_dir=resolved_output_dir,
        report_date=ref_date,
        new_announcements=new_notices,
    )

    # 5. Persist processed notice IDs (unless --dry-run)
    seen_updated = _persist_seen_ids(
        seen_ids_path=resolved_seen_path,
        existing_ids=seen_ids,
        processed_ids=processed_ids,
        dry_run=effective_dry_run,
    )

    return {
        "fetched_count": len(raw_notices),
        "new_count": len(new_notices),
        "filtered_count": len(filtered_notices),
        "selected_count": len(selected_notices),
        "mail_result": mail_result,
        "seen_ids_updated": seen_updated,
        "early_exit_reason": None,
    }


def _env_int_default(env_name: str, fallback: int) -> int:
    """Read integer default from environment variable with safe fallback."""
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return fallback
    try:
        return int(raw)
    except ValueError:
        return fallback


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for cloud_agent.main."""
    default_days = _env_int_default("LOOKBACK_DAYS", fetcher.DEFAULT_LOOKBACK_DAYS)
    default_max_rows = _env_int_default("BIZINFO_NUM_ROWS", fetcher.DEFAULT_NUM_ROWS)

    arg_parser = argparse.ArgumentParser(
        description="Run the Bizinfo Zone 1 daily announcement briefing pipeline.",
    )
    arg_parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Save HTML/Markdown previews under tmp/ without sending email "
            "or updating seen_ids.json."
        ),
    )
    arg_parser.add_argument(
        "--mock",
        action="store_true",
        help=(
            "Run the full pipeline using mock data without calling "
            "Bizinfo or Gemini APIs."
        ),
    )
    arg_parser.add_argument(
        "--demo",
        action="store_true",
        help=(
            "Run an offline demo using samples/sample_notices.json, "
            "tmp/seen_ids.json, mock AI, and forced dry-run previews."
        ),
    )
    arg_parser.add_argument(
        "--days",
        type=int,
        default=default_days,
        help="조회할 최근 일수 (기본값: 30일)",
    )
    arg_parser.add_argument(
        "--max-rows",
        type=int,
        default=default_max_rows,
        help="최대 조회 건수 (기본값: 100)",
    )
    return arg_parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for python -m cloud_agent.main."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = build_arg_parser().parse_args(argv)

    try:
        summary = run_pipeline(
            dry_run=args.dry_run,
            mock_mode=args.mock,
            demo_mode=args.demo,
            lookback_days=args.days,
            max_rows=args.max_rows,
        )
    except Exception as exc:
        logger.error("Pipeline failed: %s", exc, exc_info=True)
        return 1

    logger.info("Pipeline finished: %s", summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
