"""Gemini Structured Outputs analyzer for batch triage and self-reflection (Zone 1)."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, TypeVar

import yaml
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DEFAULT_PROMPT_CONFIG_PATH = Path(__file__).resolve().parent / "prompt_config.yaml"
DEFAULT_FILTER_CONFIG_PATH = Path(__file__).resolve().parent / "filter_config.yaml"

DEFAULT_TRIAGE_MODEL = "gemini-3.5-flash-lite"
DEFAULT_REFLECTION_MODEL = "gemini-4-hydrogen"
HARD_MAX_REFLECTION_LOOPS = 2

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)


def _get_notice_id(notice: dict[str, Any]) -> str:
    """Extract announcement ID from Bizinfo or portal notice dicts."""
    return str(notice.get("pblancId") or notice.get("itemId") or "").strip()


def _get_notice_field(notice: dict[str, Any], *keys: str) -> str:
    """Return the first non-empty string field among candidate keys."""
    for key in keys:
        val = str(notice.get(key) or "").strip()
        if val:
            return val
    return ""


class TriageItemResult(BaseModel):
    """Structured output item for Stage 1 batch triage."""

    item_id: str = Field(description="공고 고유 ID (pblancId 또는 itemId)")
    is_promising: bool = Field(description="1차 선별 통과 여부")
    category: str = Field(default="기타", description="지원사업 분야")
    reason: str = Field(default="", description="선별 또는 제외 판단 근거")
    confidence: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="선별 신뢰도(0.0~1.0)",
    )


class BatchTriageResponse(BaseModel):
    """Structured output wrapper for Stage 1 batch triage."""

    results: list[TriageItemResult] = Field(default_factory=list)


class ReflectionResult(BaseModel):
    """Structured output for Stage 2 self-reflection verification."""

    item_id: str = Field(description="공고 고유 ID (pblancId 또는 itemId)")
    is_final_selected: bool = Field(description="최종 브리핑 선정 여부")
    final_score: int = Field(
        default=3,
        ge=1,
        le=5,
        description="적합도 점수(1~5)",
    )
    target_summary: str = Field(default="", description="지원 대상 및 핵심 자격요건")
    support_scale: str = Field(default="", description="지원 규모 및 내용 요약")
    deadline_info: str = Field(default="", description="접수 마감 일정 및 유의사항")
    exclusion_risks: str = Field(default="", description="지원 제외·감점 리스크")
    needs_recheck: bool = Field(default=False, description="추가 재검증 필요 여부")
    verification_note: str = Field(default="", description="자가 검증 최종 근거")


@dataclass
class UsageStats:
    """Tracks cumulative Gemini API token consumption and call counts."""

    prompt_tokens: int = 0
    candidates_tokens: int = 0
    total_tokens: int = 0
    api_calls: int = 0


def load_prompt_config(
    config_path: Path = DEFAULT_PROMPT_CONFIG_PATH,
) -> dict[str, Any]:
    """Load prompt configuration YAML using UTF-8 encoding."""
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Prompt config file not found: {path}")

    with path.open("r", encoding="utf-8") as fp:
        loaded = yaml.safe_load(fp) or {}

    if not isinstance(loaded, dict):
        raise TypeError(f"Invalid prompt config format in {path}")
    return loaded


def _load_max_reflection_loops(
    prompt_config: dict[str, Any],
    filter_config_path: Path | None,
) -> int:
    """Resolve reflection loop cap, strictly enforcing HARD_MAX_REFLECTION_LOOPS."""
    safety_limits = prompt_config.get("safety_limits") or {}
    configured = int(
        safety_limits.get("max_reflection_loops", HARD_MAX_REFLECTION_LOOPS)
    )

    if filter_config_path is not None:
        filter_path = Path(filter_config_path)
        if filter_path.exists():
            with filter_path.open("r", encoding="utf-8") as fp:
                filter_cfg = yaml.safe_load(fp) or {}
            if isinstance(filter_cfg, dict) and "max_reflection_loops" in filter_cfg:
                configured = min(configured, int(filter_cfg["max_reflection_loops"]))

    return max(1, min(configured, HARD_MAX_REFLECTION_LOOPS))


def chunk_notices(
    notices: list[dict[str, Any]],
    batch_size: int = 10,
) -> list[list[dict[str, Any]]]:
    """Split a list of notices into batches of at most batch_size items."""
    if batch_size <= 0:
        raise ValueError("batch_size must be a positive integer.")
    if not notices:
        return []
    return [notices[i : i + batch_size] for i in range(0, len(notices), batch_size)]


def _truncate(text: str, limit: int) -> str:
    """Safely truncate text to a character ceiling."""
    if limit <= 0 or not text:
        return ""
    stripped = text.strip()
    return stripped[:limit] if len(stripped) > limit else stripped


class Analyzer:
    """Two-stage Gemini analyzer (Batch Triage -> Self-Reflection)."""

    def __init__(
        self,
        prompt_config_path: Path = DEFAULT_PROMPT_CONFIG_PATH,
        filter_config_path: Path | None = DEFAULT_FILTER_CONFIG_PATH,
        mock_mode: bool = False,
        api_key: str | None = None,
    ) -> None:
        self.prompt_config = load_prompt_config(prompt_config_path)
        self.mock_mode = mock_mode
        self.usage = UsageStats()

        models_cfg = self.prompt_config.get("models") or {}
        fallback_model = self.prompt_config.get("model_name")
        self.triage_model = str(
            models_cfg.get("triage_model") or fallback_model or DEFAULT_TRIAGE_MODEL
        )
        self.reflection_model = str(
            models_cfg.get("reflection_model")
            or fallback_model
            or DEFAULT_REFLECTION_MODEL
        )

        self.batch_size = max(1, int(self.prompt_config.get("batch_size", 10)))
        self.temperature = float(self.prompt_config.get("temperature", 0.1))

        safety_limits = self.prompt_config.get("safety_limits") or {}
        self.max_output_tokens = int(safety_limits.get("max_output_tokens", 4096))
        self.max_notice_body_chars = int(
            safety_limits.get("max_notice_body_chars", 3000)
        )
        self.max_attachment_chars = int(
            safety_limits.get("max_attachment_chars", 15000)
        )
        self.max_api_calls_per_run = int(
            safety_limits.get("max_api_calls_per_run", 30)
        )
        self.max_reflection_loops = _load_max_reflection_loops(
            self.prompt_config,
            filter_config_path,
        )

        self._client: genai.Client | None = None
        if not self.mock_mode:
            env_key = os.environ.get("GEMINI_API_KEY", "")
            resolved_key = (api_key if api_key is not None else env_key).strip()
            if not resolved_key:
                raise ValueError("GEMINI_API_KEY 환경변수가 설정되지 않았습니다.")
            self._client = genai.Client(api_key=resolved_key)

    def _call_gemini_structured(
        self,
        model_name: str,
        prompt: str,
        response_schema: type[_SchemaT],
        stage: str,
    ) -> _SchemaT:
        """Invoke Gemini API with Pydantic structured output and log token usage."""
        if self._client is None:
            raise RuntimeError("Gemini client is not initialized.")
        if self.usage.api_calls >= self.max_api_calls_per_run:
            raise RuntimeError(
                f"API call limit ({self.max_api_calls_per_run}) reached."
            )

        self.usage.api_calls += 1
        response = self._client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=response_schema,
                temperature=self.temperature,
                max_output_tokens=self.max_output_tokens,
            ),
        )

        meta = getattr(response, "usage_metadata", None)
        prompt_tokens = int(getattr(meta, "prompt_token_count", 0) or 0)
        candidates_tokens = int(getattr(meta, "candidates_token_count", 0) or 0)
        total_tokens = int(
            getattr(meta, "total_token_count", 0)
            or (prompt_tokens + candidates_tokens)
        )

        self.usage.prompt_tokens += prompt_tokens
        self.usage.candidates_tokens += candidates_tokens
        self.usage.total_tokens += total_tokens

        logger.info(
            "Gemini [%s] model=%s prompt_tokens=%d "
            "candidates_tokens=%d total_tokens=%d",
            stage,
            model_name,
            prompt_tokens,
            candidates_tokens,
            total_tokens,
        )

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, response_schema):
            return parsed

        raw_text = getattr(response, "text", "") or ""
        return response_schema.model_validate_json(raw_text)

    def _mock_batch_triage(self, batch: list[dict[str, Any]]) -> list[TriageItemResult]:
        """Return deterministic zero-cost triage decisions for mock_mode."""
        exclude_hints = ("소상공인", "전통시장", "농업", "예비창업")
        results: list[TriageItemResult] = []
        for notice in batch:
            item_id = _get_notice_id(notice)
            if not item_id:
                continue
            title = _get_notice_field(notice, "pblancNm", "title")
            contents = _get_notice_field(notice, "bsnsSumryCn", "dataContents")
            combined = f"{title} {contents}"
            excluded = any(hint in combined for hint in exclude_hints)
            results.append(
                TriageItemResult(
                    item_id=item_id,
                    is_promising=not excluded,
                    category="R&D/사업화" if not excluded else "제외대상",
                    reason=(
                        "[MOCK] 중소·벤처 일반 선별 기준 부합"
                        if not excluded
                        else "[MOCK] 일반 제외 키워드 포함"
                    ),
                    confidence=0.9 if not excluded else 0.85,
                )
            )
        logger.info("Gemini [triage:mock] processed=%d tokens=0", len(results))
        return results

    def _mock_self_reflection(self, notice: dict[str, Any]) -> ReflectionResult:
        """Return deterministic zero-cost self-reflection result for mock_mode."""
        item_id = _get_notice_id(notice)
        end_date = (
            _get_notice_field(notice, "reqstBeginEndDe", "applicationEndDate")
            or "공고문 참조"
        )
        return ReflectionResult(
            item_id=item_id,
            is_final_selected=True,
            final_score=4,
            target_summary="[MOCK] 국내 중소·벤처기업 (세부 요건 공고문 확인)",
            support_scale="[MOCK] 사업화 및 기술개발 지원",
            deadline_info=end_date,
            exclusion_risks="특이 제외 리스크 없음 (모의 검증)",
            needs_recheck=False,
            verification_note="[MOCK] 2차 자가 검증 통과",
        )

    def run_batch_triage(self, notices: list[dict[str, Any]]) -> list[TriageItemResult]:
        """Run Stage 1 batch triage across notices in chunks of batch_size."""
        if not notices:
            return []

        template = str(self.prompt_config.get("triage_prompt") or "")
        all_results: list[TriageItemResult] = []

        batches = chunk_notices(notices, self.batch_size)
        for batch_idx, batch in enumerate(batches, start=1):
            if self.mock_mode:
                all_results.extend(self._mock_batch_triage(batch))
                continue

            compact_batch = [
                {
                    "item_id": _get_notice_id(n),
                    "title": _get_notice_field(n, "pblancNm", "title"),
                    "agency": _get_notice_field(
                        n,
                        "jrsdInsttNm",
                        "excInsttNm",
                        "writerPosition",
                    ),
                    "target": _get_notice_field(n, "trgetNm"),
                    "period": _get_notice_field(
                        n,
                        "reqstBeginEndDe",
                        "applicationEndDate",
                    ),
                    "summary": _truncate(
                        _get_notice_field(n, "bsnsSumryCn", "dataContents"),
                        self.max_notice_body_chars,
                    ),
                }
                for n in batch
            ]
            prompt = template.format(
                notices_json=json.dumps(compact_batch, ensure_ascii=False, indent=2)
            )

            try:
                parsed = self._call_gemini_structured(
                    model_name=self.triage_model,
                    prompt=prompt,
                    response_schema=BatchTriageResponse,
                    stage=f"triage_batch_{batch_idx}",
                )
                all_results.extend(parsed.results)
            except Exception as exc:
                logger.error(
                    "Stage 1 batch %d triage failed and was skipped: %s",
                    batch_idx,
                    exc,
                )

        return all_results

    def run_self_reflection(
        self,
        notice: dict[str, Any],
        attachment_text: str = "",
        today: date | None = None,
    ) -> ReflectionResult | None:
        """Run Stage 2 self-reflection up to max_reflection_loops (max 2)."""
        item_id = _get_notice_id(notice)
        if not item_id:
            return None

        if self.mock_mode:
            return self._mock_self_reflection(notice)

        template = str(self.prompt_config.get("reflection_prompt") or "")
        reference_date = (today or date.today()).isoformat()
        compact_notice = {
            "item_id": item_id,
            "title": _get_notice_field(notice, "pblancNm", "title"),
            "agency": _get_notice_field(
                notice,
                "jrsdInsttNm",
                "excInsttNm",
                "writerPosition",
            ),
            "target": _get_notice_field(notice, "trgetNm"),
            "period": _get_notice_field(
                notice,
                "reqstBeginEndDe",
                "applicationEndDate",
            ),
            "summary": _truncate(
                _get_notice_field(notice, "bsnsSumryCn", "dataContents"),
                self.max_attachment_chars,
            ),
        }
        safe_attachment = _truncate(attachment_text, self.max_attachment_chars)

        previous_check_section = ""
        latest_result: ReflectionResult | None = None

        for loop_idx in range(1, self.max_reflection_loops + 1):
            prompt = template.format(
                today=reference_date,
                previous_check_section=previous_check_section,
                notice_json=json.dumps(compact_notice, ensure_ascii=False, indent=2),
                attachment_text=safe_attachment or "(첨부파일 추출 텍스트 없음)",
            )
            try:
                latest_result = self._call_gemini_structured(
                    model_name=self.reflection_model,
                    prompt=prompt,
                    response_schema=ReflectionResult,
                    stage=f"reflection_{item_id}_loop_{loop_idx}",
                )
            except Exception as exc:
                logger.error(
                    "Stage 2 self-reflection failed for itemId=%s (loop %d): %s",
                    item_id,
                    loop_idx,
                    exc,
                )
                return None

            if not latest_result.needs_recheck:
                break

            previous_check_section = (
                "\n[직전 검증 메모 (재확인 필요 사항)]\n"
                f"- 이전 판단: {latest_result.verification_note}\n"
                f"- 리스크 메모: {latest_result.exclusion_risks}\n"
                "위 항목을 최종 확정하여 needs_recheck를 false로 마무리하세요.\n"
            )

        return latest_result

    def analyze_notices(
        self,
        notices: list[dict[str, Any]],
        attachment_texts: dict[str, str] | None = None,
        today: date | None = None,
    ) -> list[dict[str, Any]]:
        """Run full 2-stage analysis and return final selected notice briefings."""
        if not notices:
            return []

        triage_results = self.run_batch_triage(notices)
        triage_by_id = {
            res.item_id: res for res in triage_results if res.is_promising
        }
        if not triage_by_id:
            logger.info("Stage 1 triage selected 0 promising notices.")
            return []

        attachments = attachment_texts or {}
        final_selected: list[dict[str, Any]] = []

        for notice in notices:
            item_id = _get_notice_id(notice)
            triage = triage_by_id.get(item_id)
            if triage is None:
                continue

            reflection = self.run_self_reflection(
                notice=notice,
                attachment_text=attachments.get(item_id, ""),
                today=today,
            )
            if reflection is None or not reflection.is_final_selected:
                continue

            enriched = dict(notice)
            enriched.update(
                {
                    "category": triage.category,
                    "triage_reason": triage.reason,
                    "triage_confidence": triage.confidence,
                    "final_score": reflection.final_score,
                    "target_summary": reflection.target_summary,
                    "support_scale": reflection.support_scale,
                    "deadline_info": reflection.deadline_info,
                    "exclusion_risks": reflection.exclusion_risks,
                    "verification_note": reflection.verification_note,
                }
            )
            final_selected.append(enriched)

        final_selected.sort(key=lambda x: int(x.get("final_score", 0)), reverse=True)
        return final_selected
