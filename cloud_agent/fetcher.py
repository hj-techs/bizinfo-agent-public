"""Data.go.kr MSS Bizinfo API fetcher and rule-based first-stage filter (Zone 1)."""

from __future__ import annotations

import html
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
import yaml

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_NUM_ROWS = 100
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "filter_config.yaml"
DEFAULT_SEEN_IDS_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "seen_ids.json"
)

LOCAL_REGION_KEYWORDS: tuple[str, ...] = (
    "서울",
    "부산",
    "대구",
    "인천",
    "광주",
    "대전",
    "울산",
    "세종",
    "경기",
    "강원",
    "충북",
    "충남",
    "충청",
    "전북",
    "전남",
    "전라",
    "경북",
    "경남",
    "경상",
    "제주",
)

PROVINCE_ALIASES: dict[str, tuple[str, ...]] = {
    "충청": ("충북", "충남"),
    "전라": ("전북", "전남"),
    "경상": ("경북", "경남"),
}

_DATE_PATTERN = re.compile(r"(\d{4})[.\-]?(\d{2})[.\-]?(\d{2})")
_HTML_BREAK_TAG_RE = re.compile(
    r"<\s*(?:br\s*/?|/\s*(?:p|div|tr|li|h[1-6]))\s*>",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def load_filter_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load YAML filter configuration from disk using UTF-8 encoding."""
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Filter config file not found: {path}")

    with path.open("r", encoding="utf-8") as fp:
        loaded = yaml.safe_load(fp) or {}

    if not isinstance(loaded, dict):
        raise TypeError(f"Invalid filter config format in {path}")
    return loaded


def load_seen_ids(seen_path: Path = DEFAULT_SEEN_IDS_PATH) -> set[str]:
    """Load previously processed announcement IDs from JSON file."""
    path = Path(seen_path)
    if not path.exists():
        return set()

    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return set()

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("Failed to parse seen_ids file %s: %s", path, exc)
        return set()

    if isinstance(data, list):
        return {str(item) for item in data if item}
    if isinstance(data, dict) and isinstance(data.get("seen_ids"), list):
        return {str(item) for item in data["seen_ids"] if item}

    logger.warning("Unexpected JSON structure in %s; returning empty set.", path)
    return set()


def save_seen_ids(seen_path: Path, seen_ids: set[str]) -> None:
    """Persist processed announcement IDs to JSON file."""
    path = Path(seen_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(sorted(seen_ids), ensure_ascii=False, indent=2)
    path.write_text(serialized + "\n", encoding="utf-8")


def _clean_html_text(raw_html: str) -> str:
    """Strip HTML tags and unescape HTML entities into readable plain text."""
    if not raw_html:
        return ""

    text = _HTML_BREAK_TAG_RE.sub("\n", raw_html)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text).replace("\xa0", " ")

    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned_lines: list[str] = []
    prev_blank = False
    for line in lines:
        if not line:
            if not prev_blank and cleaned_lines:
                cleaned_lines.append("")
            prev_blank = True
        else:
            cleaned_lines.append(line)
            prev_blank = False

    return "\n".join(cleaned_lines).strip()


def _get_element_text(parent: ET.Element, tag: str) -> str:
    """Safely extract stripped text from an XML child element."""
    elem = parent.find(tag)
    if elem is None or elem.text is None:
        return ""
    return elem.text.strip()


def _normalize_str_list(value: Any) -> list[str]:
    """Normalize a string or sequence of strings into a cleaned list."""
    if not value:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if v is not None and str(v).strip()]
    return []


def _parse_int_or_none(raw_value: Any) -> int | None:
    """Safely convert an API totalCount value to int if present."""
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        logger.warning("Invalid totalCount value in API payload: %r", raw_value)
        return None


def _parse_bizinfo_xml_with_total(
    xml_text: str,
) -> tuple[list[dict[str, Any]], int | None]:
    """Parse data.go.kr XML payload into normalized notice dicts and totalCount."""
    if not xml_text or not xml_text.strip():
        return [], None

    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError as exc:
        logger.error("Failed to parse Bizinfo XML response: %s", exc)
        raise

    result_code = _get_element_text(root, "./header/resultCode")
    result_msg = _get_element_text(root, "./header/resultMsg")
    if result_code and result_code != "00":
        logger.error(
            "Bizinfo API returned error code %s (%s)",
            result_code,
            result_msg or "unknown",
        )
        raise RuntimeError(
            f"Bizinfo API error {result_code}: {result_msg or 'unknown'}"
        )

    total_count = _parse_int_or_none(_get_element_text(root, "./body/totalCount"))
    notices: list[dict[str, Any]] = []
    for item in root.findall("./body/items/item"):
        file_names = [
            el.text.strip()
            for el in item.findall("fileName")
            if el.text and el.text.strip()
        ]
        file_urls = [
            el.text.strip()
            for el in item.findall("fileUrl")
            if el.text and el.text.strip()
        ]

        notices.append(
            {
                "itemId": _get_element_text(item, "itemId"),
                "title": _get_element_text(item, "title"),
                "dataContents": _clean_html_text(
                    _get_element_text(item, "dataContents")
                ),
                "applicationStartDate": _get_element_text(item, "applicationStartDate"),
                "applicationEndDate": _get_element_text(item, "applicationEndDate"),
                "writerName": _get_element_text(item, "writerName"),
                "writerPosition": _get_element_text(item, "writerPosition"),
                "writerPhone": _get_element_text(item, "writerPhone"),
                "writerEmail": _get_element_text(item, "writerEmail"),
                "viewUrl": _get_element_text(item, "viewUrl"),
                "fileNames": file_names,
                "fileUrls": file_urls,
            }
        )

    return notices, total_count


def parse_bizinfo_xml(xml_text: str) -> list[dict[str, Any]]:
    """Parse data.go.kr XML payload into normalized notice dicts."""
    notices, _ = _parse_bizinfo_xml_with_total(xml_text)
    return notices


def _parse_bizinfo_json_with_total(
    payload: Any,
) -> tuple[list[dict[str, Any]], int | None]:
    """Parse data.go.kr JSON payload into normalized notice dicts and totalCount."""
    if not isinstance(payload, dict):
        raise ValueError(f"Unexpected JSON payload type: {type(payload)}")

    total_count: int | None = None
    if "response" in payload and isinstance(payload["response"], dict):
        resp = payload["response"]
        header = resp.get("header") or {}
        result_code = str(header.get("resultCode") or "").strip()
        result_msg = str(header.get("resultMsg") or "").strip()
        if result_code and result_code != "00":
            logger.error(
                "Bizinfo API returned error code %s (%s)",
                result_code,
                result_msg or "unknown",
            )
            raise RuntimeError(
                f"Bizinfo API error {result_code}: {result_msg or 'unknown'}"
            )

        body = resp.get("body") or {}
        total_count = _parse_int_or_none(body.get("totalCount"))
        items_container = body.get("items")
        if isinstance(items_container, dict):
            raw_items = items_container.get("item") or []
        elif isinstance(items_container, list):
            raw_items = items_container
        else:
            raw_items = []
        if isinstance(raw_items, dict):
            raw_items = [raw_items]
    elif "jsonArray" in payload:
        raw_items = payload.get("jsonArray") or []
        total_count = _parse_int_or_none(payload.get("totalCount"))
    else:
        raw_items = []
        total_count = _parse_int_or_none(payload.get("totalCount"))

    if not isinstance(raw_items, list):
        raise ValueError(f"Unexpected items type in JSON response: {type(raw_items)}")

    notices: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if total_count is None and "totCnt" in item:
            total_count = _parse_int_or_none(item.get("totCnt"))
        if "itemId" in item or "title" in item or "dataContents" in item:
            notices.append(
                {
                    "itemId": str(item.get("itemId") or "").strip(),
                    "title": str(item.get("title") or "").strip(),
                    "dataContents": _clean_html_text(
                        str(item.get("dataContents") or "")
                    ),
                    "applicationStartDate": str(
                        item.get("applicationStartDate") or ""
                    ).strip(),
                    "applicationEndDate": str(
                        item.get("applicationEndDate") or ""
                    ).strip(),
                    "writerName": str(item.get("writerName") or "").strip(),
                    "writerPosition": str(item.get("writerPosition") or "").strip(),
                    "writerPhone": str(item.get("writerPhone") or "").strip(),
                    "writerEmail": str(item.get("writerEmail") or "").strip(),
                    "viewUrl": str(item.get("viewUrl") or "").strip(),
                    "fileNames": _normalize_str_list(
                        item.get("fileNames") or item.get("fileName")
                    ),
                    "fileUrls": _normalize_str_list(
                        item.get("fileUrls") or item.get("fileUrl")
                    ),
                }
            )
        else:
            notices.append(item)
    return notices, total_count


def parse_bizinfo_json(payload: Any) -> list[dict[str, Any]]:
    """Parse data.go.kr JSON payload into normalized notice dicts."""
    notices, _ = _parse_bizinfo_json_with_total(payload)
    return notices


def _decode_response_text(response: requests.Response) -> str | None:
    """Safely obtain UTF-8 text from response content or text attribute."""
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content).decode("utf-8", errors="replace")

    text = getattr(response, "text", None)
    if isinstance(text, str):
        return text

    return None


def _resolve_int_setting(
    explicit_value: int | None,
    env_name: str,
    default_value: int,
    *,
    min_value: int = 1,
) -> int:
    """Resolve an integer setting from explicit value, environment, or default."""
    if explicit_value is not None:
        resolved = int(explicit_value)
    else:
        raw_env = os.environ.get(env_name, "").strip()
        if not raw_env:
            resolved = default_value
        else:
            try:
                resolved = int(raw_env)
            except ValueError as exc:
                raise ValueError(
                    f"{env_name} 환경변수는 정수여야 합니다: {raw_env}"
                ) from exc

    if resolved < min_value:
        raise ValueError(
            f"{env_name} 값은 {min_value} 이상이어야 합니다: {resolved}"
        )
    return resolved


def _parse_response_page(
    response: requests.Response,
) -> tuple[list[dict[str, Any]], int | None]:
    """Decode and parse one API response page (XML or JSON) with totalCount."""
    raw_text = _decode_response_text(response)
    if raw_text is not None:
        stripped = raw_text.lstrip()
        if stripped.startswith("<"):
            return _parse_bizinfo_xml_with_total(stripped)
        if stripped:
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError as exc:
                logger.error("Failed to decode Bizinfo API JSON response: %s", exc)
                raise
            return _parse_bizinfo_json_with_total(payload)
        return [], None

    try:
        payload = response.json()
    except ValueError as exc:
        logger.error("Failed to decode Bizinfo API JSON response: %s", exc)
        raise
    return _parse_bizinfo_json_with_total(payload)


def fetch_bizinfo_notices(
    api_key: str | None = None,
    api_url: str | None = None,
    lookback_days: int | None = None,
    num_rows: int | None = None,
    num_of_rows: int | None = None,
    max_rows: int | None = None,
    page_no: int = 1,
    search_cnt: int | None = None,
    timeout: int = 15,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Fetch public support notices from the data.go.kr Bizinfo Open API."""
    if api_url is not None:
        resolved_url = api_url.strip()
    else:
        try:
            resolved_url = os.environ["BIZINFO_API_URL"].strip()
        except KeyError as exc:
            raise ValueError("BIZINFO_API_URL 환경변수가 설정되지 않았습니다.") from exc

    if not resolved_url:
        raise ValueError("BIZINFO_API_URL 환경변수가 설정되지 않았습니다.")
    if not resolved_url.startswith(("https://", "http://")):
        raise ValueError(
            "BIZINFO_API_URL 환경변수는 http:// 또는 https://로 시작해야 합니다."
        )

    env_key = os.environ.get("BIZINFO_API_KEY", "")
    resolved_key = (api_key if api_key is not None else env_key).strip()
    if not resolved_key:
        raise ValueError("BIZINFO_API_KEY 환경변수가 설정되지 않았습니다.")

    resolved_lookback = _resolve_int_setting(
        lookback_days,
        "LOOKBACK_DAYS",
        DEFAULT_LOOKBACK_DAYS,
        min_value=0,
    )
    explicit_rows = (
        num_rows
        if num_rows is not None
        else (num_of_rows if num_of_rows is not None else search_cnt)
    )
    resolved_num_rows = _resolve_int_setting(
        explicit_rows,
        "BIZINFO_NUM_ROWS",
        DEFAULT_NUM_ROWS,
        min_value=1,
    )
    resolved_max_rows = (
        int(max_rows) if max_rows is not None else resolved_num_rows
    )
    if resolved_max_rows < 1:
        raise ValueError(f"max_rows 값은 1 이상이어야 합니다: {resolved_max_rows}")
    if explicit_rows is None and max_rows is not None:
        resolved_num_rows = min(resolved_num_rows, resolved_max_rows)

    end_date_obj = today or datetime.now(KST).date()
    start_date_obj = end_date_obj - timedelta(days=resolved_lookback)
    start_date = start_date_obj.strftime("%Y-%m-%d")
    end_date = end_date_obj.strftime("%Y-%m-%d")

    all_notices: list[dict[str, Any]] = []
    current_page = max(1, int(page_no))

    while len(all_notices) < resolved_max_rows:
        params = {
            "serviceKey": resolved_key,
            "pageNo": str(current_page),
            "numOfRows": str(resolved_num_rows),
            "startDate": start_date,
            "endDate": end_date,
            "type": "json",
        }

        try:
            response = requests.get(resolved_url, params=params, timeout=timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.error("Bizinfo API request failed: %s", exc)
            raise

        page_notices, total_count = _parse_response_page(response)
        if not page_notices:
            break

        all_notices.extend(page_notices)

        if total_count is None:
            break
        if len(all_notices) >= min(total_count, resolved_max_rows):
            break

        current_page += 1

    return all_notices[:resolved_max_rows]


def filter_new_notices(
    notices: list[dict[str, Any]],
    seen_ids: set[str],
) -> list[dict[str, Any]]:
    """Return only notices whose itemId (or pblancId) has not been seen before."""
    new_notices: list[dict[str, Any]] = []
    seen_in_batch: set[str] = set()

    for notice in notices:
        notice_id = str(
            notice.get("itemId") or notice.get("pblancId") or ""
        ).strip()
        if not notice_id:
            continue
        if notice_id in seen_ids or notice_id in seen_in_batch:
            continue
        seen_in_batch.add(notice_id)
        new_notices.append(notice)

    return new_notices


def parse_deadline_date(period_text: str) -> date | None:
    """Extract the application deadline date from applicationEndDate or period text."""
    if not period_text:
        return None

    matches = _DATE_PATTERN.findall(period_text)
    if not matches:
        return None

    year_str, month_str, day_str = matches[-1]
    try:
        return datetime(int(year_str), int(month_str), int(day_str)).date()
    except ValueError:
        logger.warning("Invalid date values in deadline text: %s", period_text)
        return None


def _matches_region(notice: dict[str, Any], include_regions: list[str]) -> bool:
    """Check whether a notice matches allowed regions."""
    if not include_regions:
        return True

    region_text = " ".join(
        str(notice.get(field) or "")
        for field in (
            "title",
            "writerPosition",
            "pblancNm",
            "jrsdInsttNm",
            "excInsttNm",
            "hashTags",
        )
    )

    if any(region in region_text for region in include_regions):
        return True

    if "전국" not in include_regions:
        return False

    allowed_local_keywords = set(include_regions)
    for region in include_regions:
        allowed_local_keywords.update(PROVINCE_ALIASES.get(region, ()))

    other_regions = [
        region
        for region in LOCAL_REGION_KEYWORDS
        if region not in allowed_local_keywords
    ]
    return not any(other_region in region_text for other_region in other_regions)


def _has_excluded_keyword(notice: dict[str, Any], exclude_keywords: list[str]) -> bool:
    """Check whether a notice contains any excluded keyword."""
    if not exclude_keywords:
        return False

    searchable_text = " ".join(
        str(notice.get(field) or "")
        for field in (
            "title",
            "dataContents",
            "pblancNm",
            "bsnsSumryCn",
            "trgetNm",
            "hashTags",
        )
    )
    searchable_lower = searchable_text.lower()
    return any(
        keyword.lower() in searchable_lower
        for keyword in exclude_keywords
        if keyword
    )


def _passes_deadline_filter(
    notice: dict[str, Any],
    min_days_remaining: int,
    today: date,
) -> bool:
    """Check whether remaining days until deadline meet the configured threshold."""
    period_text = str(
        notice.get("applicationEndDate") or notice.get("reqstBeginEndDe") or ""
    ).strip()
    deadline = parse_deadline_date(period_text)

    if deadline is None:
        return not any(closed_word in period_text for closed_word in ("마감", "종료"))

    days_remaining = (deadline - today).days
    return days_remaining >= min_days_remaining


def apply_code_filters(
    notices: list[dict[str, Any]],
    config: dict[str, Any],
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Apply region, exclude-keyword, and deadline filters before any LLM call."""
    regions_cfg = config.get("regions") or {}
    keywords_cfg = config.get("keywords") or {}

    include_regions = [
        str(r).strip() for r in (regions_cfg.get("include") or []) if str(r).strip()
    ]
    exclude_keywords = [
        str(k).strip() for k in (keywords_cfg.get("exclude") or []) if str(k).strip()
    ]
    min_days_remaining = int(config.get("min_days_remaining", 0))
    reference_date = today or date.today()

    filtered: list[dict[str, Any]] = []
    for notice in notices:
        if not _matches_region(notice, include_regions):
            continue
        if _has_excluded_keyword(notice, exclude_keywords):
            continue
        if not _passes_deadline_filter(notice, min_days_remaining, reference_date):
            continue
        filtered.append(notice)

    return filtered
