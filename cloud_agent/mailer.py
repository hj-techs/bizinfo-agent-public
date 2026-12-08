"""HTML email briefing and Zone 2 Markdown report generator/sender (Zone 1)."""

from __future__ import annotations

import html
import logging
import os
import smtplib
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_TMP_DIR = Path(__file__).resolve().parent.parent / "tmp"
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def _safe_http_url(url: str) -> str:
    """Allow only http/https URLs in rendered links to prevent unsafe schemes."""
    cleaned = str(url or "").strip()
    if cleaned.startswith(("https://", "http://")):
        return cleaned
    return ""


def _get_field(notice: dict[str, Any], *keys: str, default: str = "") -> str:
    """Return the first non-empty string field among candidate keys."""
    for key in keys:
        val = str(notice.get(key) or "").strip()
        if val:
            return val
    return default


def _get_notice_id(notice: dict[str, Any]) -> str:
    """Extract normalized announcement identifier from a notice dict."""
    return _get_field(notice, "pblancId", "itemId")


def _format_notice_period(notice: dict[str, Any]) -> str:
    """Format application period or deadline text for display."""
    explicit = _get_field(notice, "deadline_info", "reqstBeginEndDe")
    if explicit:
        return explicit

    start_dt = _get_field(notice, "applicationStartDate")
    end_dt = _get_field(notice, "applicationEndDate")
    if start_dt and end_dt:
        return f"{start_dt} ~ {end_dt}"
    if end_dt:
        return end_dt
    if start_dt:
        return f"{start_dt} ~"
    return "공고문 확인"


def _escape_md_cell(text: str) -> str:
    """Escape pipe characters and collapse newlines for Markdown table cells."""
    return " ".join(str(text or "").split()).replace("|", "\\|")


def _get_attachments(notice: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Extract attachment names and URLs from Bizinfo or normalized keys."""
    raw_urls = notice.get("fileUrls") or _get_field(
        notice,
        "flpthNm",
        "printFlpthNm",
    )
    raw_names = notice.get("fileNames") or _get_field(
        notice,
        "fileNm",
        "printFileNm",
    )

    if isinstance(raw_urls, str):
        urls = [u.strip() for u in raw_urls.split("@") if u.strip()]
    else:
        urls = [str(u).strip() for u in (raw_urls or []) if str(u).strip()]

    if isinstance(raw_names, str):
        names = [n.strip() for n in raw_names.split("@") if n.strip()]
    else:
        names = [str(n).strip() for n in (raw_names or []) if str(n).strip()]

    return names, urls


def _render_new_announcements_html_section(
    new_announcements: list[dict[str, Any]],
    selected_ids: set[str],
) -> str:
    """Render HTML summary table for all newly registered announcements."""
    rows_html: list[str] = []
    for item in new_announcements:
        item_id = _get_notice_id(item)
        is_selected = bool(item_id and item_id in selected_ids)
        status_html = (
            '<span style="color:#15803d;font-weight:bold;">✅ 선별</span>'
            if is_selected
            else '<span style="color:#64748b;">제외</span>'
        )
        title_text = html.escape(
            _get_field(item, "pblancNm", "title", default="제목 없음")
        )
        view_url = _safe_http_url(_get_field(item, "pblancUrl", "viewUrl"))
        title_cell = (
            f'<a href="{html.escape(view_url, quote=True)}" '
            f'style="color:#1a4b8c;text-decoration:none;">{title_text}</a>'
            if view_url
            else title_text
        )
        agency = html.escape(
            _get_field(
                item,
                "jrsdInsttNm",
                "excInsttNm",
                "writerPosition",
                default="-",
            )
        )
        period = html.escape(_format_notice_period(item))
        rows_html.append(
            f"""
            <tr>
              <td style="padding:8px 10px;border-bottom:1px solid #e2e8f0;
                         white-space:nowrap;">{status_html}</td>
              <td style="padding:8px 10px;border-bottom:1px solid #e2e8f0;">
                {title_cell}
              </td>
              <td style="padding:8px 10px;border-bottom:1px solid #e2e8f0;">
                {agency}
              </td>
              <td style="padding:8px 10px;border-bottom:1px solid #e2e8f0;
                         white-space:nowrap;">{period}</td>
            </tr>
            """
        )

    rows_joined = "\n".join(rows_html)
    return f"""
    <div style="margin-top:24px;border:1px solid #d9e2ec;border-radius:8px;
                padding:16px;background:#ffffff;">
      <h3 style="margin:0 0 12px 0;font-size:16px;color:#102a43;">
        📋 신규 등록 공고 전체 목록 (총 {len(new_announcements)}건)
      </h3>
      <table style="width:100%;border-collapse:collapse;font-size:13px;
                    color:#334e68;text-align:left;">
        <thead>
          <tr style="background:#f0f4f8;color:#102a43;">
            <th style="padding:8px 10px;border-bottom:2px solid #cbd5e1;
                       white-space:nowrap;">선별 여부</th>
            <th style="padding:8px 10px;border-bottom:2px solid #cbd5e1;">공고명</th>
            <th style="padding:8px 10px;border-bottom:2px solid #cbd5e1;">
              주관/소관기관
            </th>
            <th style="padding:8px 10px;border-bottom:2px solid #cbd5e1;
                       white-space:nowrap;">접수기간</th>
          </tr>
        </thead>
        <tbody>
          {rows_joined}
        </tbody>
      </table>
    </div>
    """


def render_html_briefing(
    notices: list[dict[str, Any]],
    report_date: date | None = None,
    new_announcements: list[dict[str, Any]] | None = None,
) -> str:
    """Render selected notices into an escaped, readable HTML email briefing."""
    date_str = (report_date or date.today()).isoformat()
    cards: list[str] = []

    for idx, notice in enumerate(notices, start=1):
        item_id = html.escape(_get_field(notice, "pblancId", "itemId", default="-"))
        title = html.escape(
            _get_field(notice, "pblancNm", "title", default="제목 없음")
        )
        category = html.escape(
            _get_field(notice, "category", "pldirSportRealmLclasCodeNm", default="일반")
        )
        writer_pos = html.escape(
            _get_field(
                notice,
                "jrsdInsttNm",
                "excInsttNm",
                "writerPosition",
                default="-",
            )
        )
        score = int(notice.get("final_score", 0))
        deadline = html.escape(
            _get_field(
                notice,
                "deadline_info",
                "reqstBeginEndDe",
                "applicationEndDate",
                default="공고문 확인",
            )
        )
        target_summary = html.escape(
            _get_field(notice, "target_summary", "trgetNm", default="-")
        )
        support_scale = html.escape(
            _get_field(notice, "support_scale", "bsnsSumryCn", default="-")
        )
        exclusion_risks = html.escape(
            _get_field(notice, "exclusion_risks", default="특이사항 없음")
        )
        verification_note = html.escape(
            _get_field(notice, "verification_note", default="-")
        )

        view_url = _safe_http_url(_get_field(notice, "pblancUrl", "viewUrl"))
        if view_url and not view_url.startswith(("http://", "https://")):
            view_url = ""
        title_html = (
            f'<a href="{html.escape(view_url, quote=True)}" '
            f'style="color:#1a4b8c;text-decoration:none;">{title}</a>'
            if view_url
            else title
        )

        file_names, file_urls = _get_attachments(notice)
        attachment_links: list[str] = []
        for f_idx, f_url in enumerate(file_urls):
            safe_url = _safe_http_url(str(f_url))
            if not safe_url:
                continue
            label = (
                str(file_names[f_idx])
                if f_idx < len(file_names)
                else f"첨부파일 {f_idx + 1}"
            )
            attachment_links.append(
                f'<a href="{html.escape(safe_url, quote=True)}" '
                f'style="color:#2563eb;">{html.escape(label)}</a>'
            )
        attachments_html = " | ".join(attachment_links) if attachment_links else "없음"

        cards.append(
            f"""
            <div style="border:1px solid #d9e2ec;border-radius:8px;padding:16px;
                        margin-bottom:16px;background:#ffffff;">
              <div style="font-size:12px;color:#486581;margin-bottom:6px;">
                #{idx} · ID {item_id} · [{category}] · 소관: {writer_pos}
                · 적합도: <strong>{score}/5</strong>
              </div>
              <h3 style="margin:0 0 10px 0;font-size:16px;color:#102a43;">
                {title_html}
              </h3>
              <table style="width:100%;border-collapse:collapse;font-size:13px;
                            color:#334e68;">
                <tr>
                  <td style="width:110px;padding:4px 0;font-weight:bold;">접수/마감</td>
                  <td style="padding:4px 0;">{deadline}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;font-weight:bold;">지원대상</td>
                  <td style="padding:4px 0;">{target_summary}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;font-weight:bold;">지원내용</td>
                  <td style="padding:4px 0;">{support_scale}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;font-weight:bold;">유의/제외</td>
                  <td style="padding:4px 0;color:#b45309;">{exclusion_risks}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;font-weight:bold;">검증메모</td>
                  <td style="padding:4px 0;">{verification_note}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;font-weight:bold;">첨부파일</td>
                  <td style="padding:4px 0;">{attachments_html}</td>
                </tr>
              </table>
            </div>
            """
        )

    if cards:
        cards_joined = "\n".join(cards)
    elif new_announcements:
        cards_joined = """
        <div style="border:1px solid #d9e2ec;border-radius:8px;padding:20px;
                    margin-bottom:16px;background:#ffffff;color:#486581;
                    font-size:14px;">
          AI 조건에 부합하는 선별 공고가 없습니다.
        </div>
        """
    else:
        cards_joined = ""

    selected_ids = {
        notice_id
        for notice in notices
        if (notice_id := _get_notice_id(notice))
    }
    new_list_html = (
        _render_new_announcements_html_section(new_announcements, selected_ids)
        if new_announcements
        else ""
    )
    new_count_badge = (
        f" · 신규 공고 총 <strong>{len(new_announcements)}건</strong>"
        if new_announcements is not None
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="ko">
<head><meta charset="utf-8" /></head>
<body style="font-family:'Malgun Gothic','Apple SD Gothic Neo',sans-serif;
             background:#f5f7fa;margin:0;padding:24px;color:#102a43;">
  <div style="max-width:760px;margin:0 auto;">
    <div style="background:#102a43;color:#ffffff;padding:20px 24px;
                border-radius:8px;margin-bottom:20px;">
      <h2 style="margin:0 0 6px 0;font-size:20px;">
        정부지원사업 일일 AI 브리핑 ({html.escape(date_str)})
      </h2>
      <div style="font-size:13px;color:#bcccdc;">
        선별·자가검증 완료 공고 총 <strong>{len(notices)}건</strong>{new_count_badge}
        (Zone 1 비식별 브리핑)
      </div>
    </div>
    {cards_joined}
    {new_list_html}
    <p style="font-size:12px;color:#627d98;text-align:center;margin-top:24px;">
      첨부된 Markdown(.md) 파일을 로컬 Gemini Notebook(Zone 2)에 업로드하여
      기업 매칭에 활용하세요.
    </p>
  </div>
</body>
</html>
"""


def render_notebook_markdown(
    notices: list[dict[str, Any]],
    report_date: date | None = None,
    new_announcements: list[dict[str, Any]] | None = None,
) -> str:
    """Render selected notices as Markdown for Zone 2 (local Gemini Notebook)."""
    date_str = (report_date or date.today()).isoformat()
    lines = [
        f"# 정부지원사업 선별 공고 브리핑 ({date_str})",
        "",
        f"- **기준일자**: {date_str}",
        f"- **최종 선별 건수**: {len(notices)}건",
    ]
    if new_announcements is not None:
        lines.append(f"- **신규 등록 건수**: {len(new_announcements)}건")
    lines.extend(
        [
            "- **보안 등급**: Zone 1 공개 공고 요약 (피컨설팅 기업 식별정보 미포함)",
            "",
            "---",
            "",
        ]
    )

    if not notices and new_announcements:
        lines.extend(
            [
                "AI 조건에 부합하는 선별 공고가 없습니다.",
                "",
                "---",
                "",
            ]
        )

    for idx, notice in enumerate(notices, start=1):
        item_id = _get_field(notice, "pblancId", "itemId", default="-")
        title = _get_field(notice, "pblancNm", "title", default="제목 없음")
        category = _get_field(
            notice,
            "category",
            "pldirSportRealmLclasCodeNm",
            default="일반",
        )
        writer_pos = _get_field(
            notice,
            "jrsdInsttNm",
            "excInsttNm",
            "writerPosition",
            default="-",
        )
        score = int(notice.get("final_score", 0))
        deadline = _get_field(
            notice,
            "deadline_info",
            "reqstBeginEndDe",
            "applicationEndDate",
            default="공고문 확인",
        )
        target_summary = _get_field(notice, "target_summary", "trgetNm", default="-")
        support_scale = _get_field(
            notice,
            "support_scale",
            "bsnsSumryCn",
            default="-",
        )
        exclusion_risks = _get_field(
            notice,
            "exclusion_risks",
            default="특이사항 없음",
        )
        verification_note = _get_field(notice, "verification_note", default="-")
        view_url = _get_field(notice, "pblancUrl", "viewUrl")
        file_names, file_urls = _get_attachments(notice)

        lines.extend(
            [
                f"## {idx}. {title}",
                f"- **공고 ID**: `{item_id}`",
                f"- **분야 / 소관**: {category} / {writer_pos}",
                f"- **적합도 점수**: {score} / 5",
                f"- **접수·마감**: {deadline}",
                f"- **지원 대상**: {target_summary}",
                f"- **지원 규모·내용**: {support_scale}",
                f"- **유의·제외 리스크**: {exclusion_risks}",
                f"- **자가검증 근거**: {verification_note}",
            ]
        )
        if view_url:
            lines.append(f"- **공고 원문**: {view_url}")
        if file_urls:
            lines.append("- **첨부파일**:")
            for f_idx, f_url in enumerate(file_urls):
                label = (
                    str(file_names[f_idx])
                    if f_idx < len(file_names)
                    else f"첨부파일 {f_idx + 1}"
                )
                lines.append(f"  - [{label}]({f_url})")
        lines.extend(["", "---", ""])

    if new_announcements:
        selected_ids = {
            notice_id
            for notice in notices
            if (notice_id := _get_notice_id(notice))
        }
        lines.extend(
            [
                f"## 📋 신규 등록 공고 전체 목록 (총 {len(new_announcements)}건)",
                "",
                "| 선별 여부 | 공고명 | 주관/소관기관 | 접수기간 |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for item in new_announcements:
            item_id = _get_notice_id(item)
            status = "✅ 선별" if item_id and item_id in selected_ids else "제외"
            title = _escape_md_cell(
                _get_field(item, "pblancNm", "title", default="제목 없음")
            )
            view_url = _safe_http_url(_get_field(item, "pblancUrl", "viewUrl"))
            title_col = f"[{title}]({view_url})" if view_url else title
            agency = _escape_md_cell(
                _get_field(
                    item,
                    "jrsdInsttNm",
                    "excInsttNm",
                    "writerPosition",
                    default="-",
                )
            )
            period = _escape_md_cell(_format_notice_period(item))
            lines.append(f"| {status} | {title_col} | {agency} | {period} |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _parse_recipients(raw_recipients: str) -> list[str]:
    """Split comma-separated recipient email addresses."""
    return [addr.strip() for addr in raw_recipients.split(",") if addr.strip()]


def send_or_preview_briefing(
    notices: list[dict[str, Any]],
    dry_run: bool = False,
    output_dir: Path = DEFAULT_TMP_DIR,
    report_date: date | None = None,
    subject_prefix: str = "[기업마당 AI 브리핑]",
    new_announcements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send HTML + .md briefing via Gmail SMTP or save previews in dry_run mode."""
    if not notices and not new_announcements:
        logger.info(
            "선별 공고 및 신규 공고가 모두 0건이므로 이메일을 발송하지 않고 종료합니다."
        )
        return {
            "sent": False,
            "dry_run": dry_run,
            "count": 0,
            "new_count": 0,
            "html_path": None,
            "md_path": None,
        }

    ref_date = report_date or date.today()
    date_str = ref_date.isoformat()
    html_body = render_html_briefing(
        notices,
        report_date=ref_date,
        new_announcements=new_announcements,
    )
    md_content = render_notebook_markdown(
        notices,
        report_date=ref_date,
        new_announcements=new_announcements,
    )

    if dry_run:
        target_dir = Path(output_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        html_path = target_dir / f"briefing_{date_str}.html"
        md_path = target_dir / f"notebook_briefing_{date_str}.md"

        html_path.write_text(html_body, encoding="utf-8")
        md_path.write_text(md_content, encoding="utf-8")
        logger.info(
            "Dry-run preview saved: html=%s, md=%s",
            html_path,
            md_path,
        )
        return {
            "sent": False,
            "dry_run": True,
            "count": len(notices),
            "new_count": len(new_announcements or []),
            "html_path": html_path,
            "md_path": md_path,
        }

    gmail_user = os.environ.get("GMAIL_USER", "").strip()
    gmail_app_password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    recipient_raw = os.environ.get("RECIPIENT_EMAIL", "").strip()
    recipients = _parse_recipients(recipient_raw)

    if not gmail_user or not gmail_app_password or not recipients:
        raise ValueError(
            "GMAIL_USER, GMAIL_APP_PASSWORD, RECIPIENT_EMAIL "
            "환경변수를 모두 설정해야 합니다."
        )

    msg = EmailMessage()
    if notices:
        msg["Subject"] = (
            f"{subject_prefix} {date_str} 유망 지원사업 {len(notices)}건"
        )
    else:
        msg["Subject"] = (
            f"{subject_prefix} {date_str} 선별 공고 없음 "
            f"(신규 {len(new_announcements or [])}건)"
        )
    msg["From"] = gmail_user
    msg["To"] = ", ".join(recipients)
    msg.set_content(md_content, charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")
    msg.add_attachment(
        md_content.encode("utf-8"),
        maintype="text",
        subtype="markdown",
        filename=f"notebook_briefing_{date_str}.md",
    )

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
        server.login(gmail_user, gmail_app_password)
        server.send_message(msg)

    logger.info(
        "Briefing email sent successfully: count=%d, new_count=%d, recipients=%d",
        len(notices),
        len(new_announcements or []),
        len(recipients),
    )
    return {
        "sent": True,
        "dry_run": False,
        "count": len(notices),
        "new_count": len(new_announcements or []),
        "recipients": recipients,
        "html_path": None,
        "md_path": None,
    }
