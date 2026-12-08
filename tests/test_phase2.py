"""Zero-cost mocked unit tests for Phase 2 (Gemini analyzer and HTML/MD mailer)."""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from cloud_agent import analyzer, mailer


def _make_notice(
    item_id: str,
    title: str,
    contents: str = "중소기업 기술사업화 지원",
    end_date: str = "20261201 ~ 20261220",
) -> dict:
    return {
        "pblancId": item_id,
        "pblancNm": title,
        "bsnsSumryCn": contents,
        "reqstBeginEndDe": end_date,
        "jrsdInsttNm": "중소벤처기업부",
        "pblancUrl": (
            "https://www.bizinfo.go.kr/web/lay1/bbs/S1T122C128/AS/74/"
            f"view.do?pblancId={item_id}"
        ),
        "fileNm": f"공고_{item_id}.pdf",
        "flpthNm": (
            "https://www.bizinfo.go.kr/cmm/fms/"
            f"getImageFile.do?atchFileId={item_id}"
        ),
    }


class TestPromptConfigAndChunking:
    def test_load_default_prompt_config(self) -> None:
        cfg = analyzer.load_prompt_config()
        assert cfg["models"]["triage_model"] == "gemini-3.5-flash-lite"
        assert cfg["models"]["reflection_model"] == "gemini-4-hydrogen"
        assert cfg["batch_size"] == 10
        assert cfg["safety_limits"]["max_reflection_loops"] == 2
        assert "{notices_json}" in cfg["triage_prompt"]
        assert "{attachment_text}" in cfg["reflection_prompt"]

    def test_chunk_notices(self) -> None:
        items = [{"itemId": str(i)} for i in range(25)]
        chunks = analyzer.chunk_notices(items, batch_size=10)
        assert [len(c) for c in chunks] == [10, 10, 5]

        with pytest.raises(ValueError, match="positive integer"):
            analyzer.chunk_notices(items, batch_size=0)


class TestAnalyzer:
    def test_missing_gemini_api_key_raises_in_live_mode(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        with pytest.raises(ValueError, match="GEMINI_API_KEY"):
            analyzer.Analyzer(mock_mode=False)

    def test_mock_mode_works_without_api_key_and_is_deterministic(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        az = analyzer.Analyzer(mock_mode=True)

        notices = [
            _make_notice("1001", "2026년 AI 바우처 지원사업"),
            _make_notice("1002", "소상공인 전통시장 활성화 지원"),
        ]
        results = az.analyze_notices(notices, today=date(2026, 12, 6))

        assert len(results) == 1
        assert results[0]["pblancId"] == "1001"
        assert results[0]["final_score"] == 4
        assert az.usage.api_calls == 0
        assert az.usage.total_tokens == 0

    @patch("cloud_agent.analyzer.genai.Client")
    def test_batch_triage_and_self_reflection_with_token_logging(
        self,
        mock_client_cls: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")

        notices = [
            _make_notice(f"N{i}", f"지원사업 공고 {i}") for i in range(1, 13)
        ]

        batch1_resp = SimpleNamespace(
            parsed=analyzer.BatchTriageResponse(
                results=[
                    analyzer.TriageItemResult(
                        item_id=f"N{i}",
                        is_promising=(i == 1),
                        category="R&D",
                        reason="기술개발 적합" if i == 1 else "제외",
                        confidence=0.92,
                    )
                    for i in range(1, 11)
                ]
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=500,
                candidates_token_count=150,
                total_token_count=650,
            ),
        )
        batch2_resp = SimpleNamespace(
            parsed=analyzer.BatchTriageResponse(
                results=[
                    analyzer.TriageItemResult(
                        item_id=f"N{i}",
                        is_promising=(i == 11),
                        category="수출",
                        reason="수출 바우처 적합" if i == 11 else "제외",
                        confidence=0.88,
                    )
                    for i in range(11, 13)
                ]
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=200,
                candidates_token_count=60,
                total_token_count=260,
            ),
        )
        reflect_n1_resp = SimpleNamespace(
            parsed=analyzer.ReflectionResult(
                item_id="N1",
                is_final_selected=True,
                final_score=5,
                target_summary="업력 3년 이상 중소기업",
                support_scale="최대 3억원",
                deadline_info="2026-12-20 마감",
                exclusion_risks="자부담 25% 필요",
                needs_recheck=False,
                verification_note="핵심 요건 충족",
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=800,
                candidates_token_count=200,
                total_token_count=1000,
            ),
        )
        reflect_n11_resp = SimpleNamespace(
            parsed=analyzer.ReflectionResult(
                item_id="N11",
                is_final_selected=False,
                final_score=2,
                target_summary="소상공인 전용",
                support_scale="500만원",
                deadline_info="2026-12-20",
                exclusion_risks="첨부파일 내 소상공인 한정 명시",
                needs_recheck=False,
                verification_note="2차 검증에서 제외",
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=700,
                candidates_token_count=180,
                total_token_count=880,
            ),
        )

        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = [
            batch1_resp,
            batch2_resp,
            reflect_n1_resp,
            reflect_n11_resp,
        ]
        mock_client_cls.return_value = mock_client

        az = analyzer.Analyzer(mock_mode=False)
        with caplog.at_level(logging.INFO):
            final = az.analyze_notices(
                notices,
                attachment_texts={"N1": "최대 3억원 지원", "N11": "소상공인 전용"},
                today=date(2026, 12, 6),
            )

        assert len(final) == 1
        assert final[0]["pblancId"] == "N1"
        assert final[0]["final_score"] == 5
        assert az.usage.api_calls == 4
        assert az.usage.prompt_tokens == 2200
        assert az.usage.candidates_tokens == 590
        assert az.usage.total_tokens == 2790
        assert "prompt_tokens=500" in caplog.text

        calls = mock_client.models.generate_content.call_args_list
        assert calls[0].kwargs["model"] == "gemini-3.5-flash-lite"
        assert calls[1].kwargs["model"] == "gemini-3.5-flash-lite"
        assert calls[2].kwargs["model"] == "gemini-4-hydrogen"
        assert calls[3].kwargs["model"] == "gemini-4-hydrogen"

    @patch("cloud_agent.analyzer.genai.Client")
    def test_reflection_loop_cap_hard_limited_to_two(
        self,
        mock_client_cls: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")

        # Even if YAML asks for 5 loops, Analyzer must cap to 2.
        custom_prompt = tmp_path / "prompt.yaml"
        custom_prompt.write_text(
            "models:\n"
            "  triage_model: gemini-3.5-flash-lite\n"
            "  reflection_model: gemini-4-hydrogen\n"
            "safety_limits:\n"
            "  max_reflection_loops: 5\n"
            "reflection_prompt: |\n"
            "  {today} {previous_check_section} {notice_json} {attachment_text}\n",
            encoding="utf-8",
        )

        always_recheck = SimpleNamespace(
            parsed=analyzer.ReflectionResult(
                item_id="N1",
                is_final_selected=True,
                final_score=3,
                needs_recheck=True,
                verification_note="재확인 요청",
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=10,
                candidates_token_count=10,
                total_token_count=20,
            ),
        )
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = always_recheck
        mock_client_cls.return_value = mock_client

        az = analyzer.Analyzer(
            prompt_config_path=custom_prompt,
            filter_config_path=None,
            mock_mode=False,
        )
        assert az.max_reflection_loops == 2

        result = az.run_self_reflection(_make_notice("N1", "테스트 공고"))
        assert result is not None
        assert mock_client.models.generate_content.call_count == 2

    @patch("cloud_agent.analyzer.genai.Client")
    def test_batch_and_reflection_error_isolation(
        self,
        mock_client_cls: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
        notices = [_make_notice(f"N{i}", f"공고 {i}") for i in range(1, 12)]

        batch2_ok = SimpleNamespace(
            parsed=analyzer.BatchTriageResponse(
                results=[
                    analyzer.TriageItemResult(
                        item_id="N11",
                        is_promising=True,
                        category="AI",
                        reason="유망",
                        confidence=0.9,
                    )
                ]
            ),
            usage_metadata=None,
        )
        reflect_ok = SimpleNamespace(
            text=analyzer.ReflectionResult(
                item_id="N11",
                is_final_selected=True,
                final_score=4,
            ).model_dump_json(),
            parsed=None,
            usage_metadata=None,
        )

        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = [
            RuntimeError("Batch 1 transient failure"),
            batch2_ok,
            reflect_ok,
        ]
        mock_client_cls.return_value = mock_client

        az = analyzer.Analyzer(mock_mode=False)
        final = az.analyze_notices(notices)
        assert [item["pblancId"] for item in final] == ["N11"]


class TestMailer:
    def test_render_html_and_markdown_escapes_and_includes_fields(self) -> None:
        notices = [
            {
                **_make_notice("1072991", "2027년 <script>alert(1)</script> 지원공고"),
                "category": "R&D",
                "final_score": 5,
                "target_summary": "중소기업",
                "support_scale": "최대 5억원",
                "deadline_info": "2026-12-23",
                "exclusion_risks": "없음",
                "verification_note": "요건 충족",
            }
        ]
        ref_date = date(2026, 12, 6)

        html_out = mailer.render_html_briefing(notices, report_date=ref_date)
        md_out = mailer.render_notebook_markdown(notices, report_date=ref_date)

        assert "<script>" not in html_out
        assert "&lt;script&gt;" in html_out
        assert "1072991" in html_out
        assert "최대 5억원" in html_out

        assert "# 정부지원사업 선별 공고 브리핑 (2026-12-06)" in md_out
        assert "`1072991`" in md_out
        assert "[공고_1072991.pdf]" in md_out

    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    def test_zero_notices_skips_send_and_file_creation(
        self,
        mock_smtp: MagicMock,
        tmp_path: Path,
    ) -> None:
        res = mailer.send_or_preview_briefing(
            [],
            dry_run=True,
            output_dir=tmp_path,
            report_date=date(2026, 12, 6),
        )
        assert res["sent"] is False
        assert res["count"] == 0
        assert res["html_path"] is None
        assert list(tmp_path.iterdir()) == []
        mock_smtp.assert_not_called()

    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    def test_dry_run_saves_html_and_md_without_smtp(
        self,
        mock_smtp: MagicMock,
        tmp_path: Path,
    ) -> None:
        notices = [
            {
                **_make_notice("1072991", "2027년 창업중심대학 공고"),
                "final_score": 4,
                "category": "사업화",
            }
        ]
        res = mailer.send_or_preview_briefing(
            notices,
            dry_run=True,
            output_dir=tmp_path,
            report_date=date(2026, 12, 6),
        )

        assert res["sent"] is False
        assert res["dry_run"] is True
        assert res["count"] == 1
        assert res["html_path"] == tmp_path / "briefing_2026-12-06.html"
        assert res["md_path"] == tmp_path / "notebook_briefing_2026-12-06.md"
        assert res["html_path"].exists()
        assert res["md_path"].exists()
        assert "2027년 창업중심대학 공고" in res["md_path"].read_text(encoding="utf-8")
        mock_smtp.assert_not_called()

    def test_missing_smtp_env_raises_value_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("GMAIL_USER", raising=False)
        monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
        monkeypatch.delenv("RECIPIENT_EMAIL", raising=False)

        with pytest.raises(ValueError, match="GMAIL_USER"):
            mailer.send_or_preview_briefing(
                [_make_notice("1072991", "테스트 공고")],
                dry_run=False,
            )

    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    def test_live_send_uses_smtp_ssl_and_attaches_markdown(
        self,
        mock_smtp_cls: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GMAIL_USER", "sender@example.com")
        monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass-1234")
        monkeypatch.setenv("RECIPIENT_EMAIL", "a@example.com, b@example.com")

        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        res = mailer.send_or_preview_briefing(
            [{**_make_notice("1072991", "테스트 지원공고"), "final_score": 5}],
            dry_run=False,
            report_date=date(2026, 12, 6),
        )

        assert res["sent"] is True
        assert res["count"] == 1
        assert res["recipients"] == ["a@example.com", "b@example.com"]
        mock_smtp_cls.assert_called_once_with("smtp.gmail.com", 465, timeout=30)
        mock_server.login.assert_called_once_with("sender@example.com", "app-pass-1234")
        mock_server.send_message.assert_called_once()

        sent_msg = mock_server.send_message.call_args.args[0]
        assert sent_msg["To"] == "a@example.com, b@example.com"
        attachment_filenames = [
            part.get_filename() for part in sent_msg.iter_attachments()
        ]
        assert "notebook_briefing_2026-12-06.md" in attachment_filenames

    def test_render_html_and_markdown_include_new_announcements_table(self) -> None:
        selected = [
            {
                **_make_notice("101", "AI 기술개발 지원사업"),
                "final_score": 5,
                "category": "R&D",
            }
        ]
        new_announcements = [
            selected[0],
            _make_notice(
                "102",
                "소상공인 <script>x</script> 점포 지원",
                end_date="20261201 ~ 20261231",
            ),
        ]
        ref_date = date(2026, 12, 7)

        html_out = mailer.render_html_briefing(
            selected,
            report_date=ref_date,
            new_announcements=new_announcements,
        )
        md_out = mailer.render_notebook_markdown(
            selected,
            report_date=ref_date,
            new_announcements=new_announcements,
        )

        assert "📋 신규 등록 공고 전체 목록 (총 2건)" in html_out
        assert "✅ 선별" in html_out
        assert "제외" in html_out
        assert "view.do?pblancId=102" in html_out
        assert "<script>" not in html_out
        assert "&lt;script&gt;x&lt;/script&gt;" in html_out

        assert "## 📋 신규 등록 공고 전체 목록 (총 2건)" in md_out
        assert "| ✅ 선별 | [AI 기술개발 지원사업]" in md_out
        assert "| 제외 | [소상공인 <script>x</script> 점포 지원]" in md_out

    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    def test_zero_selected_with_new_announcements_renders_and_sends(
        self,
        mock_smtp_cls: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        new_announcements = [
            _make_notice("201", "부산 해양 스타트업 육성"),
            _make_notice("202", "소상공인 디지털 전환 지원"),
        ]
        ref_date = date(2026, 12, 7)

        preview = mailer.send_or_preview_briefing(
            [],
            dry_run=True,
            output_dir=tmp_path,
            report_date=ref_date,
            new_announcements=new_announcements,
        )
        assert preview["sent"] is False
        assert preview["count"] == 0
        assert preview["new_count"] == 2
        html_text = preview["html_path"].read_text(encoding="utf-8")
        md_text = preview["md_path"].read_text(encoding="utf-8")
        assert "AI 조건에 부합하는 선별 공고가 없습니다." in html_text
        assert "📋 신규 등록 공고 전체 목록 (총 2건)" in html_text
        assert "AI 조건에 부합하는 선별 공고가 없습니다." in md_text
        assert "## 📋 신규 등록 공고 전체 목록 (총 2건)" in md_text
        mock_smtp_cls.assert_not_called()

        monkeypatch.setenv("GMAIL_USER", "sender@example.com")
        monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass")
        monkeypatch.setenv("RECIPIENT_EMAIL", "team@example.com")
        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        live_res = mailer.send_or_preview_briefing(
            [],
            dry_run=False,
            report_date=ref_date,
            new_announcements=new_announcements,
        )
        assert live_res["sent"] is True
        assert live_res["new_count"] == 2
        sent_msg = mock_server.send_message.call_args.args[0]
        assert "선별 공고 없음 (신규 2건)" in sent_msg["Subject"]
