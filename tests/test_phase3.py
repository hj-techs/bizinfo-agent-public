"""Zero-cost mocked integration tests for Phase 3 (cloud_agent.main pipeline)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from cloud_agent import analyzer, fetcher, mailer, main


def _make_notice(
    item_id: str,
    title: str,
    *,
    region_inst: str = "중소벤처기업부",
    summary: str = "중소·벤처기업 기술사업화 지원",
    period: str = "20261201 ~ 20261225",
    file_url: str = "https://example.go.kr/file.pdf",
    file_name: str = "공고문.pdf",
) -> dict:
    return {
        "pblancId": item_id,
        "pblancNm": title,
        "jrsdInsttNm": region_inst,
        "trgetNm": "중소기업",
        "bsnsSumryCn": summary,
        "reqstBeginEndDe": period,
        "pblancUrl": f"https://www.bizinfo.go.kr/view.do?pblancId={item_id}",
        "flpthNm": file_url,
        "fileNm": file_name,
    }


class TestEarlyExit:
    @patch("cloud_agent.main.mailer.send_or_preview_briefing")
    @patch("cloud_agent.main.analyzer.Analyzer")
    @patch("cloud_agent.main.parser.parse_attachment_from_url")
    @patch("cloud_agent.main.fetcher.fetch_bizinfo_notices")
    def test_zero_new_notices_exits_early_without_llm_or_mailer(
        self,
        mock_fetch: MagicMock,
        mock_parse: MagicMock,
        mock_analyzer_cls: MagicMock,
        mock_mailer: MagicMock,
        tmp_path: Path,
    ) -> None:
        seen_path = tmp_path / "data" / "seen_ids.json"
        fetcher.save_seen_ids(seen_path, {"PBLN_EXISTING"})
        before_content = seen_path.read_text(encoding="utf-8")

        mock_fetch.return_value = [
            _make_notice("PBLN_EXISTING", "이미 처리한 공고"),
        ]

        summary = main.run_pipeline(
            dry_run=False,
            mock_mode=False,
            seen_ids_path=seen_path,
            output_dir=tmp_path / "tmp",
            today=date(2026, 12, 7),
        )

        assert summary["new_count"] == 0
        assert summary["filtered_count"] == 0
        assert summary["selected_count"] == 0
        assert summary["early_exit_reason"] == "no_new_notices"
        assert summary["seen_ids_updated"] is False
        mock_parse.assert_not_called()
        mock_analyzer_cls.assert_not_called()
        mock_mailer.assert_not_called()
        assert seen_path.read_text(encoding="utf-8") == before_content

    @patch("cloud_agent.main.mailer.send_or_preview_briefing")
    @patch("cloud_agent.main.analyzer.Analyzer")
    @patch("cloud_agent.main.parser.parse_attachment_from_url")
    @patch("cloud_agent.main.fetcher.fetch_bizinfo_notices")
    def test_zero_filtered_notices_skips_llm_and_sends_new_list(
        self,
        mock_fetch: MagicMock,
        mock_parse: MagicMock,
        mock_analyzer_cls: MagicMock,
        mock_mailer: MagicMock,
        tmp_path: Path,
    ) -> None:
        seen_path = tmp_path / "data" / "seen_ids.json"
        mock_fetch.return_value = [
            _make_notice(
                "PBLN_BUSAN",
                "[부산] 해양 스타트업 육성",
                region_inst="부산광역시",
            ),
            _make_notice(
                "PBLN_SMALL",
                "[서울] 소상공인 점포 지원",
                region_inst="서울특별시",
                summary="전통시장 소상공인 전용",
            ),
        ]
        mock_mailer.return_value = {
            "sent": True,
            "dry_run": False,
            "count": 0,
            "new_count": 2,
        }

        summary = main.run_pipeline(
            dry_run=False,
            mock_mode=False,
            seen_ids_path=seen_path,
            output_dir=tmp_path / "tmp",
            today=date(2026, 12, 7),
        )

        assert summary["new_count"] == 2
        assert summary["filtered_count"] == 0
        assert summary["selected_count"] == 0
        assert summary["early_exit_reason"] == "no_filtered_notices"
        assert summary["seen_ids_updated"] is True
        mock_parse.assert_not_called()
        mock_analyzer_cls.assert_not_called()
        mock_mailer.assert_called_once()
        assert mock_mailer.call_args.args[0] == []
        assert len(mock_mailer.call_args.kwargs["new_announcements"]) == 2
        assert fetcher.load_seen_ids(seen_path) == {"PBLN_BUSAN", "PBLN_SMALL"}


class TestFullPipelineAndSeenIds:
    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    @patch("cloud_agent.analyzer.genai.Client")
    @patch("cloud_agent.main.parser.parse_attachment_from_url")
    @patch("cloud_agent.main.fetcher.fetch_bizinfo_notices")
    def test_live_pipeline_updates_seen_ids_and_sends_email(
        self,
        mock_fetch: MagicMock,
        mock_parse: MagicMock,
        mock_genai_client_cls: MagicMock,
        mock_smtp_cls: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
        monkeypatch.setenv("GMAIL_USER", "sender@example.com")
        monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass")
        monkeypatch.setenv("RECIPIENT_EMAIL", "team@example.com")

        seen_path = tmp_path / "data" / "seen_ids.json"
        fetcher.save_seen_ids(seen_path, {"OLD_001"})

        mock_fetch.return_value = [
            _make_notice("OLD_001", "기존 처리 완료 공고"),
            _make_notice(
                "NEW_PASS_001",
                "[서울] AI 기술사업화 지원사업",
                region_inst="서울특별시",
            ),
            _make_notice(
                "NEW_EXCL_002",
                "[서울] 소상공인 디지털 지원",
                region_inst="서울특별시",
            ),
        ]
        mock_parse.return_value = "지원대상: 업력 7년 이내 중소기업, 최대 3억원 지원"

        triage_resp = SimpleNamespace(
            parsed=analyzer.BatchTriageResponse(
                results=[
                    analyzer.TriageItemResult(
                        item_id="NEW_PASS_001",
                        is_promising=True,
                        category="R&D",
                        reason="기술사업화 적합",
                        confidence=0.95,
                    )
                ]
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=300,
                candidates_token_count=100,
                total_token_count=400,
            ),
        )
        reflect_resp = SimpleNamespace(
            parsed=analyzer.ReflectionResult(
                item_id="NEW_PASS_001",
                is_final_selected=True,
                final_score=5,
                target_summary="중소기업",
                support_scale="최대 3억원",
                deadline_info="2026-12-25",
                exclusion_risks="특이사항 없음",
                needs_recheck=False,
                verification_note="자격 요건 부합",
            ),
            usage_metadata=SimpleNamespace(
                prompt_token_count=400,
                candidates_token_count=120,
                total_token_count=520,
            ),
        )
        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = [triage_resp, reflect_resp]
        mock_genai_client_cls.return_value = mock_client

        mock_smtp_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_smtp_server

        summary = main.run_pipeline(
            dry_run=False,
            mock_mode=False,
            seen_ids_path=seen_path,
            output_dir=tmp_path / "tmp",
            today=date(2026, 12, 7),
        )

        assert summary["fetched_count"] == 3
        assert summary["new_count"] == 2
        assert summary["filtered_count"] == 1
        assert summary["selected_count"] == 1
        assert summary["seen_ids_updated"] is True
        assert summary["mail_result"]["sent"] is True

        mock_parse.assert_called_once()
        mock_smtp_server.send_message.assert_called_once()
        assert fetcher.load_seen_ids(seen_path) == {
            "OLD_001",
            "NEW_PASS_001",
            "NEW_EXCL_002",
        }

    @patch("cloud_agent.main.mailer.send_or_preview_briefing")
    @patch("cloud_agent.analyzer.genai.Client")
    @patch("cloud_agent.main.parser.parse_attachment_from_url")
    @patch("cloud_agent.main.fetcher.fetch_bizinfo_notices")
    def test_attachment_error_isolated_and_zero_selected_sends_new_list_mail(
        self,
        mock_fetch: MagicMock,
        mock_parse: MagicMock,
        mock_genai_client_cls: MagicMock,
        mock_mailer: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")
        seen_path = tmp_path / "data" / "seen_ids.json"

        mock_fetch.return_value = [
            _make_notice("NEW_001", "2026년 제조 혁신 R&D 지원사업"),
        ]
        mock_parse.side_effect = RuntimeError("unexpected parser crash")
        mock_mailer.return_value = {
            "sent": True,
            "dry_run": False,
            "count": 0,
            "new_count": 1,
        }

        triage_resp = SimpleNamespace(
            parsed=analyzer.BatchTriageResponse(
                results=[
                    analyzer.TriageItemResult(
                        item_id="NEW_001",
                        is_promising=False,
                        category="기타",
                        reason="제외 기준 해당",
                        confidence=0.8,
                    )
                ]
            ),
            usage_metadata=None,
        )
        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = triage_resp
        mock_genai_client_cls.return_value = mock_client

        summary = main.run_pipeline(
            dry_run=False,
            mock_mode=False,
            seen_ids_path=seen_path,
            output_dir=tmp_path / "tmp",
            today=date(2026, 12, 7),
        )

        assert summary["selected_count"] == 0
        assert summary["mail_result"]["sent"] is True
        assert summary["seen_ids_updated"] is True
        mock_mailer.assert_called_once()
        assert mock_mailer.call_args.args[0] == []
        assert len(mock_mailer.call_args.kwargs["new_announcements"]) == 1
        assert fetcher.load_seen_ids(seen_path) == {"NEW_001"}


class TestDryRunAndCli:
    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    def test_dry_run_preserves_existing_seen_ids_and_writes_previews(
        self,
        mock_smtp_cls: MagicMock,
        tmp_path: Path,
    ) -> None:
        seen_path = tmp_path / "data" / "seen_ids.json"
        fetcher.save_seen_ids(seen_path, {"KEEP_ONLY_001"})
        original_text = seen_path.read_text(encoding="utf-8")
        out_dir = tmp_path / "tmp"

        summary = main.run_pipeline(
            dry_run=True,
            mock_mode=True,
            seen_ids_path=seen_path,
            output_dir=out_dir,
            today=date(2026, 12, 7),
        )

        assert summary["selected_count"] == 2
        assert summary["seen_ids_updated"] is False
        assert summary["mail_result"]["sent"] is False
        assert summary["mail_result"]["dry_run"] is True
        assert (out_dir / "briefing_2026-12-07.html").exists()
        assert (out_dir / "notebook_briefing_2026-12-07.md").exists()
        assert seen_path.read_text(encoding="utf-8") == original_text
        mock_smtp_cls.assert_not_called()

    def test_cli_mock_dry_run_does_not_create_seen_ids_file(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen_path = tmp_path / "data" / "seen_ids.json"
        out_dir = tmp_path / "tmp"
        monkeypatch.setattr(fetcher, "DEFAULT_SEEN_IDS_PATH", seen_path)
        monkeypatch.setattr(mailer, "DEFAULT_TMP_DIR", out_dir)
        monkeypatch.delenv("BIZINFO_API_URL", raising=False)
        monkeypatch.delenv("BIZINFO_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)

        exit_code = main.main(["--mock", "--dry-run"])

        assert exit_code == 0
        assert not seen_path.exists()
        assert len(list(out_dir.glob("briefing_*.html"))) == 1
        assert len(list(out_dir.glob("notebook_briefing_*.md"))) == 1

    def test_cli_live_mode_fails_when_bizinfo_env_missing(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen_path = tmp_path / "data" / "seen_ids.json"
        monkeypatch.setattr(fetcher, "DEFAULT_SEEN_IDS_PATH", seen_path)
        monkeypatch.delenv("BIZINFO_API_URL", raising=False)
        monkeypatch.delenv("BIZINFO_API_KEY", raising=False)

        exit_code = main.main(["--dry-run"])
        assert exit_code == 1

    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    @patch("cloud_agent.main.fetcher.fetch_bizinfo_notices")
    def test_cli_days_and_max_rows_passed_and_zero_selected_sends_mail(
        self,
        mock_fetch: MagicMock,
        mock_smtp_cls: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen_path = tmp_path / "data" / "seen_ids.json"
        monkeypatch.setattr(fetcher, "DEFAULT_SEEN_IDS_PATH", seen_path)
        monkeypatch.setenv("GMAIL_USER", "sender@example.com")
        monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass")
        monkeypatch.setenv("RECIPIENT_EMAIL", "team@example.com")

        mock_fetch.return_value = [
            _make_notice(
                "NEW_BUSAN_01",
                "[부산] 해양 스타트업 지원",
                region_inst="부산광역시",
            )
        ]
        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        exit_code = main.main(["--days", "14", "--max-rows", "200"])

        assert exit_code == 0
        mock_fetch.assert_called_once_with(
            lookback_days=14,
            max_rows=200,
            today=None,
        )
        mock_server.send_message.assert_called_once()
        sent_msg = mock_server.send_message.call_args.args[0]
        assert "선별 공고 없음 (신규 1건)" in sent_msg["Subject"]
        assert fetcher.load_seen_ids(seen_path) == {"NEW_BUSAN_01"}

    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    @patch("cloud_agent.main.parser.parse_attachment_from_url")
    @patch("cloud_agent.fetcher.requests.get")
    def test_cli_dry_run_demo_runs_offline_and_writes_outputs(
        self,
        mock_requests_get: MagicMock,
        mock_parse_attachment: MagicMock,
        mock_smtp_cls: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        data_seen_path = tmp_path / "data" / "seen_ids.json"
        fetcher.save_seen_ids(data_seen_path, {"1073062", "1072991", "1072735"})
        original_data_seen = data_seen_path.read_text(encoding="utf-8")

        out_dir = tmp_path / "tmp"
        monkeypatch.setattr(fetcher, "DEFAULT_SEEN_IDS_PATH", data_seen_path)
        monkeypatch.setattr(mailer, "DEFAULT_TMP_DIR", out_dir)
        for env_key in (
            "BIZINFO_API_URL",
            "BIZINFO_API_KEY",
            "GEMINI_API_KEY",
            "GMAIL_USER",
            "GMAIL_APP_PASSWORD",
            "RECIPIENT_EMAIL",
        ):
            monkeypatch.delenv(env_key, raising=False)

        exit_code = main.main(["--dry-run", "--demo"])

        assert exit_code == 0
        mock_requests_get.assert_not_called()
        mock_parse_attachment.assert_not_called()
        mock_smtp_cls.assert_not_called()
        assert data_seen_path.read_text(encoding="utf-8") == original_data_seen
        assert not (out_dir / "seen_ids.json").exists()

        html_files = list(out_dir.glob("briefing_*.html"))
        md_files = list(out_dir.glob("notebook_briefing_*.md"))
        assert len(html_files) == 1
        assert len(md_files) == 1

        html_content = html_files[0].read_text(encoding="utf-8")
        md_content = md_files[0].read_text(encoding="utf-8")
        assert "📋 신규 등록 공고 전체 목록 (총 6건)" in html_content
        assert "✅ 선별" in html_content
        assert "제외" in html_content
        assert "2027년 신성장 분야 혁신기업 육성 참여기업 모집공고" in html_content
        assert "## 📋 신규 등록 공고 전체 목록 (총 6건)" in md_content

    @patch("cloud_agent.mailer.smtplib.SMTP_SSL")
    def test_cli_demo_without_dry_run_flag_forces_dry_run(
        self,
        mock_smtp_cls: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        data_seen_path = tmp_path / "data" / "seen_ids.json"
        out_dir = tmp_path / "tmp"
        monkeypatch.setattr(fetcher, "DEFAULT_SEEN_IDS_PATH", data_seen_path)
        monkeypatch.setattr(mailer, "DEFAULT_TMP_DIR", out_dir)
        monkeypatch.setenv("GMAIL_USER", "sender@example.com")
        monkeypatch.setenv("GMAIL_APP_PASSWORD", "app-pass")
        monkeypatch.setenv("RECIPIENT_EMAIL", "team@example.com")

        exit_code = main.main(["--demo"])

        assert exit_code == 0
        mock_smtp_cls.assert_not_called()
        assert not data_seen_path.exists()
        assert not (out_dir / "seen_ids.json").exists()
        assert len(list(out_dir.glob("briefing_*.html"))) == 1
        assert len(list(out_dir.glob("notebook_briefing_*.md"))) == 1
