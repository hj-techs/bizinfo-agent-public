"""Zero-cost mocked unit tests for Phase 1 (fetcher, code filters, and parser)."""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pymupdf
import pytest
import requests

from cloud_agent import fetcher, parser

SAMPLE_XML_RESPONSE = """<?xml version="1.0" encoding="UTF-8"?>
<response>
  <header>
    <resultCode>00</resultCode>
    <resultMsg>NORMAL_CODE</resultMsg>
  </header>
  <body>
    <numOfRows>2</numOfRows>
    <pageNo>1</pageNo>
    <totalCount>2232</totalCount>
    <items>
      <item>
        <itemId>1072991</itemId>
        <title><![CDATA[2027년 창업중심대학 신규 주관기관 모집공고]]></title>
        <dataContents><![CDATA[<br />
대학&middot;청년&middot;지역 창업 활성화를 위해 모집합니다.<br />
&nbsp;
<div data-hjsonver="1.0" id="hwpEditorBoardContent">□ 신청기간<br />
◦ 2026년 12월 2일(수) ~ 23일(수) 16:00까지<br />
* 대전광역시 유성구 대학로99</div>]]></dataContents>
        <applicationStartDate />
        <applicationEndDate />
        <writerName>김명경</writerName>
        <writerPosition>청년정책과</writerPosition>
        <writerPhone>044-204-7955</writerPhone>
        <writerEmail>z111@korea.kr</writerEmail>
        <viewUrl><![CDATA[https://www.mss.go.kr/site/smba/ex/bbs/View.do?cbIdx=310&bcIdx=1072991]]></viewUrl>
        <fileName><![CDATA[2027년_창업중심대학_신규_주관기관_모집공고.hwpx]]></fileName>
        <fileUrl><![CDATA[https://www.mss.go.kr/common/board/Download.do?bcIdx=1072991&cbIdx=310&streFileNm=15a56ead.hwpx]]></fileUrl>
        <fileName><![CDATA[2027년_창업중심대학_신규_주관기관_모집공고.pdf]]></fileName>
        <fileUrl><![CDATA[https://www.mss.go.kr/common/board/Download.do?bcIdx=1072991&cbIdx=310&streFileNm=6134e3e5.pdf]]></fileUrl>
      </item>
      <item>
        <itemId>1072735</itemId>
        <title><![CDATA[2026년도 중소기업 정책자금 융자계획 변경공고]]></title>
        <dataContents><![CDATA[변경공고 &quot;긴급경영안정자금&quot; 안내<br />
중소벤처기업부장관]]></dataContents>
        <applicationStartDate>2026-11-25</applicationStartDate>
        <applicationEndDate />
        <writerName>김한우리</writerName>
        <writerPosition>기업금융과</writerPosition>
        <writerPhone>044-204-7526</writerPhone>
        <writerEmail>woori44@korea.kr</writerEmail>
        <viewUrl><![CDATA[https://www.mss.go.kr/site/smba/ex/bbs/View.do?cbIdx=310&bcIdx=1072735]]></viewUrl>
        <fileName><![CDATA[변경공고.pdf]]></fileName>
        <fileUrl><![CDATA[https://www.mss.go.kr/common/board/Download.do?bcIdx=1072735&streFileNm=488795fd.pdf]]></fileUrl>
      </item>
    </items>
  </body>
</response>
"""


class TestConfigAndSeenIds:
    def test_load_default_filter_config(self) -> None:
        config = fetcher.load_filter_config()
        assert isinstance(config["regions"]["include"], list)
        assert isinstance(config["keywords"]["exclude"], list)
        assert config["min_days_remaining"] == 3
        assert config["max_text_chars"] == 15000

    def test_load_seen_ids_missing_file_returns_empty_set(
        self,
        tmp_path: Path,
    ) -> None:
        missing_path = tmp_path / "data" / "seen_ids.json"
        assert fetcher.load_seen_ids(missing_path) == set()

    def test_save_and_load_seen_ids_round_trip(self, tmp_path: Path) -> None:
        seen_path = tmp_path / "data" / "seen_ids.json"
        ids = {"1072991", "1072735"}
        fetcher.save_seen_ids(seen_path, ids)

        assert seen_path.exists()
        assert fetcher.load_seen_ids(seen_path) == ids

    def test_filter_new_notices_excludes_seen_and_duplicates(self) -> None:
        notices = [
            {"itemId": "1072735", "title": "기존 공고"},
            {"itemId": "1072991", "title": "신규 공고 1"},
            {"itemId": "1072991", "title": "신규 공고 1 중복"},
            {"itemId": "", "title": "ID 누락"},
            {"itemId": "1073000", "title": "신규 공고 2"},
        ]
        result = fetcher.filter_new_notices(notices, seen_ids={"1072735"})
        assert [item["itemId"] for item in result] == ["1072991", "1073000"]


class TestFetchBizinfoNotices:
    def test_missing_or_empty_api_url_raises_value_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BIZINFO_API_KEY", "dummy-test-key")
        monkeypatch.delenv("BIZINFO_API_URL", raising=False)
        with pytest.raises(ValueError, match="BIZINFO_API_URL"):
            fetcher.fetch_bizinfo_notices()

        monkeypatch.setenv("BIZINFO_API_URL", "   ")
        with pytest.raises(ValueError, match="BIZINFO_API_URL"):
            fetcher.fetch_bizinfo_notices()

    def test_missing_api_key_raises_value_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BIZINFO_API_URL", "https://apis.data.go.kr/1421000/test")
        monkeypatch.delenv("BIZINFO_API_KEY", raising=False)
        with pytest.raises(ValueError, match="BIZINFO_API_KEY"):
            fetcher.fetch_bizinfo_notices()

    @patch("cloud_agent.fetcher.requests.get")
    def test_fetch_bizinfo_notices_xml_success(
        self,
        mock_get: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        test_url = "https://apis.data.go.kr/1421000/mssBizService_v2/getbizList_v2"
        monkeypatch.setenv("BIZINFO_API_URL", test_url)
        monkeypatch.setenv("BIZINFO_API_KEY", "decoded-test-key")

        mock_response = MagicMock()
        mock_response.content = SAMPLE_XML_RESPONSE.encode("utf-8")
        mock_get.return_value = mock_response

        notices = fetcher.fetch_bizinfo_notices(
            num_of_rows=2,
            page_no=1,
            today=date(2026, 12, 7),
        )

        assert len(notices) == 2
        assert notices[0]["itemId"] == "1072991"
        assert notices[0]["title"] == "2027년 창업중심대학 신규 주관기관 모집공고"
        assert "대학·청년·지역 창업 활성화" in notices[0]["dataContents"]
        assert "<div" not in notices[0]["dataContents"]
        assert notices[0]["writerPosition"] == "청년정책과"
        assert len(notices[0]["fileNames"]) == 2
        assert len(notices[0]["fileUrls"]) == 2
        assert notices[1]["itemId"] == "1072735"
        assert notices[1]["applicationStartDate"] == "2026-11-25"
        assert notices[1]["applicationEndDate"] == ""

        mock_get.assert_called_once()
        args, kwargs = mock_get.call_args
        assert args[0] == test_url
        assert kwargs["params"] == {
            "serviceKey": "decoded-test-key",
            "pageNo": "1",
            "numOfRows": "2",
            "startDate": "2026-11-07",
            "endDate": "2026-12-07",
            "type": "json",
        }

    @patch("cloud_agent.fetcher.requests.get")
    def test_fetch_bizinfo_notices_json_success(
        self,
        mock_get: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        test_url = "https://apis.data.go.kr/1421000/mssBizService_v2/getbizList_v2"
        monkeypatch.setenv("BIZINFO_API_URL", test_url)
        monkeypatch.setenv("BIZINFO_API_KEY", "decoded-test-key")

        mock_response = MagicMock()
        mock_response.content = None
        mock_response.text = None
        mock_response.json.return_value = {
            "response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL_CODE"},
                "body": {
                    "items": {
                        "item": [
                            {
                                "itemId": "2001",
                                "title": "2026년 AI R&D 지원사업",
                                "dataContents": "AI<br />지원",
                                "applicationEndDate": "2026-12-31",
                                "writerPosition": "기술개발과",
                                "fileName": "notice.pdf",
                                "fileUrl": "https://www.mss.go.kr/download.do?id=2001",
                            }
                        ]
                    }
                },
            }
        }
        mock_get.return_value = mock_response

        notices = fetcher.fetch_bizinfo_notices(search_cnt=50)

        assert len(notices) == 1
        assert notices[0]["itemId"] == "2001"
        assert notices[0]["fileUrls"] == ["https://www.mss.go.kr/download.do?id=2001"]
        _, kwargs = mock_get.call_args
        assert kwargs["params"]["numOfRows"] == "50"
        assert kwargs["params"]["type"] == "json"

    @patch("cloud_agent.fetcher.datetime")
    @patch("cloud_agent.fetcher.requests.get")
    def test_fetch_bizinfo_notices_kst_14day_params_and_env_defaults(
        self,
        mock_get: MagicMock,
        mock_datetime: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BIZINFO_API_URL", "https://apis.data.go.kr/1421000/test")
        monkeypatch.setenv("BIZINFO_API_KEY", "dummy-test-key")
        monkeypatch.setenv("LOOKBACK_DAYS", "14")
        monkeypatch.setenv("BIZINFO_NUM_ROWS", "50")

        # 2026-12-06 20:00 UTC == 2026-12-07 05:00 KST (verifies UTC+9 rollover)
        mock_datetime.now.return_value = datetime(
            2026,
            12,
            6,
            20,
            0,
            0,
            tzinfo=timezone.utc,
        ).astimezone(fetcher.KST)

        mock_resp = MagicMock()
        mock_resp.content = None
        mock_resp.text = None
        mock_resp.json.return_value = {
            "response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL_CODE"},
                "body": {"totalCount": 1, "items": {"item": []}},
            }
        }
        mock_get.return_value = mock_resp

        fetcher.fetch_bizinfo_notices()

        mock_get.assert_called_once()
        params = mock_get.call_args.kwargs["params"]
        assert params["startDate"] == "2026-11-23"
        assert params["endDate"] == "2026-12-07"
        assert params["numOfRows"] == "50"
        assert (
            date.fromisoformat(params["endDate"])
            - date.fromisoformat(params["startDate"])
        ).days == 14

    @patch("cloud_agent.fetcher.requests.get")
    def test_fetch_bizinfo_notices_pagination_respects_total_count_and_max_rows(
        self,
        mock_get: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BIZINFO_API_URL", "https://apis.data.go.kr/1421000/test")
        monkeypatch.setenv("BIZINFO_API_KEY", "dummy-test-key")

        page1 = MagicMock()
        page1.content = None
        page1.text = None
        page1.json.return_value = {
            "response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL_CODE"},
                "body": {
                    "totalCount": 3,
                    "items": {
                        "item": [
                            {"itemId": "1", "title": "공고 1"},
                            {"itemId": "2", "title": "공고 2"},
                        ]
                    },
                },
            }
        }
        page2 = MagicMock()
        page2.content = None
        page2.text = None
        page2.json.return_value = {
            "response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL_CODE"},
                "body": {
                    "totalCount": 3,
                    "items": {"item": [{"itemId": "3", "title": "공고 3"}]},
                },
            }
        }
        mock_get.side_effect = [page1, page2]

        notices = fetcher.fetch_bizinfo_notices(
            lookback_days=7,
            num_rows=2,
            max_rows=5,
            today=date(2026, 12, 7),
        )
        assert [n["itemId"] for n in notices] == ["1", "2", "3"]
        assert mock_get.call_count == 2
        assert mock_get.call_args_list[0].kwargs["params"]["pageNo"] == "1"
        assert mock_get.call_args_list[1].kwargs["params"]["pageNo"] == "2"

        mock_get.reset_mock()
        mock_get.side_effect = [page1]
        capped = fetcher.fetch_bizinfo_notices(
            lookback_days=7,
            num_rows=2,
            max_rows=2,
            today=date(2026, 12, 7),
        )
        assert [n["itemId"] for n in capped] == ["1", "2"]
        mock_get.assert_called_once()

    @patch("cloud_agent.fetcher.requests.get")
    def test_fetch_bizinfo_notices_http_401_logs_and_raises(
        self,
        mock_get: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("BIZINFO_API_URL", "https://apis.data.go.kr/1421000/test")
        monkeypatch.setenv("BIZINFO_API_KEY", "bad-key")

        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = requests.HTTPError("401 Unauthorized")
        mock_get.return_value = mock_resp

        with caplog.at_level(logging.ERROR), pytest.raises(requests.HTTPError):
            fetcher.fetch_bizinfo_notices()
        assert "401 Unauthorized" in caplog.text

    @patch("cloud_agent.fetcher.requests.get")
    def test_fetch_bizinfo_notices_timeout_logs_and_raises(
        self,
        mock_get: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("BIZINFO_API_URL", "https://apis.data.go.kr/1421000/test")
        monkeypatch.setenv("BIZINFO_API_KEY", "dummy-test-key")
        mock_get.side_effect = requests.Timeout("timed out")

        with caplog.at_level(logging.ERROR), pytest.raises(requests.Timeout):
            fetcher.fetch_bizinfo_notices()
        assert "timed out" in caplog.text

    @patch("cloud_agent.fetcher.requests.get")
    def test_fetch_bizinfo_notices_api_error_code_raises(
        self,
        mock_get: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setenv("BIZINFO_API_URL", "https://apis.data.go.kr/1421000/test")
        monkeypatch.setenv("BIZINFO_API_KEY", "dummy-test-key")

        err_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<response><header><resultCode>30</resultCode>"
            "<resultMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</resultMsg>"
            "</header></response>"
        )
        mock_resp = MagicMock()
        mock_resp.content = err_xml.encode("utf-8")
        mock_get.return_value = mock_resp

        with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match="30"):
            fetcher.fetch_bizinfo_notices()
        assert "30" in caplog.text


class TestApplyCodeFilters:
    @pytest.fixture
    def sample_config(self) -> dict:
        return {
            "regions": {"include": ["전국", "서울", "경기"]},
            "keywords": {"exclude": ["소상공인", "전통시장", "농업"]},
            "min_days_remaining": 3,
        }

    def test_region_keyword_and_deadline_filters(self, sample_config: dict) -> None:
        today = date(2026, 12, 6)
        parsed_sample = fetcher.parse_bizinfo_xml(SAMPLE_XML_RESPONSE)
        notices = [
            *parsed_sample,
            {
                "itemId": "PASS_LOCAL",
                "title": "[서울] 2026년 유망 중소기업 기술사업화 지원",
                "writerPosition": "서울지방중소벤처기업청",
                "dataContents": "기술 고도화 및 시제품 제작 지원",
                "applicationEndDate": "2026-12-09",  # 딱 3일 남음
            },
            {
                "itemId": "PASS_ONGOING",
                "title": "[경기] 수출 판로 개척 상시 모집",
                "writerPosition": "경기도",
                "dataContents": "해외 마케팅 바우처 지원",
                "applicationEndDate": "예산 소진 시까지",
            },
            {
                "itemId": "FAIL_OTHER_REGION",
                "title": "[부산] 해양 바이오 스타트업 육성",
                "writerPosition": "부산광역시",
                "dataContents": "부산 소재 기업 대상",
                "applicationEndDate": "20261220",
            },
            {
                "itemId": "FAIL_EXCLUDE_KEYWORD",
                "title": "[서울] 소상공인 디지털 전환 지원",
                "writerPosition": "서울특별시",
                "dataContents": "영세 점포 키오스크 보급",
                "applicationEndDate": "2026-12-20",
            },
            {
                "itemId": "FAIL_DEADLINE_SOON",
                "title": "[경기] 마감 임박 제조 혁신 지원",
                "writerPosition": "경기도",
                "dataContents": "스마트공장 구축",
                "applicationEndDate": "2026-12-08",  # 2일 남음 (< 3)
            },
            {
                "itemId": "FAIL_EXPIRED",
                "title": "[서울] 이미 마감된 공고",
                "writerPosition": "서울특별시",
                "dataContents": "사업화 자금 지원",
                "applicationEndDate": "20261205",  # 기마감
            },
            {
                "itemId": "FAIL_CLOSED_TEXT",
                "title": "[서울] 접수 종료 공고",
                "writerPosition": "서울특별시",
                "dataContents": "사업화 자금 지원",
                "applicationEndDate": "접수마감",
            },
        ]

        filtered = fetcher.apply_code_filters(notices, sample_config, today=today)
        assert [n["itemId"] for n in filtered] == [
            "1072991",
            "1072735",
            "PASS_LOCAL",
            "PASS_ONGOING",
        ]

    def test_strict_local_region_without_nationwide(self) -> None:
        config = {
            "regions": {"include": ["서울"]},
            "keywords": {"exclude": []},
            "min_days_remaining": 0,
        }
        notices = [
            {
                "itemId": "SEOUL",
                "title": "서울 AI 지원",
                "writerPosition": "서울특별시",
            },
            {
                "itemId": "CENTRAL",
                "title": "전국 공고",
                "writerPosition": "청년정책과",
            },
        ]
        filtered = fetcher.apply_code_filters(notices, config, today=date(2026, 12, 6))
        assert [n["itemId"] for n in filtered] == ["SEOUL"]


class TestParser:
    def test_truncate_text(self) -> None:
        assert parser.truncate_text("  안녕하세요  ", max_chars=20) == "안녕하세요"
        assert parser.truncate_text("A" * 50, max_chars=15) == "A" * 15
        assert parser.truncate_text("ABC", max_chars=0) == ""

    @patch("cloud_agent.parser.pymupdf.open")
    def test_extract_text_from_pdf_success_and_truncate(
        self,
        mock_pymupdf_open: MagicMock,
        tmp_path: Path,
    ) -> None:
        pdf_path = tmp_path / "sample.pdf"
        pdf_path.write_bytes(b"%PDF-1.4 fake")

        page1 = MagicMock()
        page1.get_text.return_value = "첫 번째 페이지 내용"
        page2 = MagicMock()
        page2.get_text.return_value = "두 번째 페이지 " + ("가" * 100)

        mock_doc = MagicMock()
        mock_doc.__iter__.return_value = iter([page1, page2])
        mock_pymupdf_open.return_value = mock_doc

        text = parser.extract_text_from_pdf(pdf_path, max_chars=30)

        assert len(text) == 30
        assert text.startswith("첫 번째 페이지 내용")
        mock_doc.close.assert_called_once()

    def test_extract_text_from_in_memory_pdf_bytes(self) -> None:
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Bizinfo Phase 1 PDF Smoke Test")
        pdf_bytes = doc.tobytes()
        doc.close()

        extracted = parser.extract_text_from_pdf(pdf_bytes, max_chars=15000)
        assert "Bizinfo Phase 1 PDF Smoke Test" in extracted

    @patch("cloud_agent.parser.pymupdf.open")
    def test_extract_text_from_pdf_error_returns_empty_and_logs(
        self,
        mock_pymupdf_open: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        mock_pymupdf_open.side_effect = RuntimeError("corrupted pdf stream")

        with caplog.at_level(logging.WARNING):
            result = parser.extract_text_from_pdf(b"not-a-pdf")

        assert result == ""
        assert "Failed to parse PDF attachment" in caplog.text

    @patch("cloud_agent.parser.TextExtractor")
    def test_extract_text_from_hwpx_success_and_truncate(
        self,
        mock_extractor_cls: MagicMock,
        tmp_path: Path,
    ) -> None:
        hwpx_path = tmp_path / "notice.hwpx"
        hwpx_path.write_bytes(b"PK\x03\x04fake-hwpx")

        mock_extractor = MagicMock()
        mock_extractor.extract_text.return_value = "지원대상: 중소기업 " + ("나" * 50)
        mock_extractor_cls.return_value.__enter__.return_value = mock_extractor

        result = parser.extract_text_from_hwpx(hwpx_path, max_chars=20)
        assert len(result) == 20
        assert result.startswith("지원대상: 중소기업")

    @patch("cloud_agent.parser.TextExtractor")
    def test_extract_text_from_hwpx_bytes_and_error_isolation(
        self,
        mock_extractor_cls: MagicMock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        mock_extractor_cls.side_effect = ValueError("invalid hwpx archive")

        with caplog.at_level(logging.WARNING):
            result = parser.extract_text_from_hwpx(b"bad-hwpx-bytes")

        assert result == ""
        assert "Failed to parse HWPX attachment" in caplog.text

    @patch("cloud_agent.parser.extract_text_from_hwpx")
    @patch("cloud_agent.parser.extract_text_from_pdf")
    @patch("cloud_agent.parser.requests.get")
    def test_parse_attachment_from_url_handles_multiple_and_errors(
        self,
        mock_get: MagicMock,
        mock_pdf_extract: MagicMock,
        mock_hwpx_extract: MagicMock,
    ) -> None:
        # 1st URL fails (HTTP 500), 2nd URL succeeds (PDF), 3rd is unsupported (.hwp)
        err_resp = MagicMock()
        err_resp.raise_for_status.side_effect = requests.HTTPError("500 Server Error")

        pdf_resp = MagicMock()
        pdf_resp.content = b"%PDF-1.4 content"
        pdf_resp.headers = {
            "Content-Disposition": 'attachment; filename="notice.pdf"',
            "Content-Type": "application/pdf",
        }

        hwp_resp = MagicMock()
        hwp_resp.content = b"legacy-hwp-binary"
        hwp_resp.headers = {"Content-Disposition": 'attachment; filename="legacy.hwp"'}

        mock_get.side_effect = [err_resp, pdf_resp, hwp_resp]
        mock_pdf_extract.return_value = "추출된 공고문 본문"

        combined_url = (
            "https://example.go.kr/broken.pdf"
            "@https://example.go.kr/getImageFile.do?id=1"
            "@https://example.go.kr/legacy.hwp"
        )
        result = parser.parse_attachment_from_url(combined_url, max_chars=15000)

        assert result == "추출된 공고문 본문"
        mock_pdf_extract.assert_called_once()
        mock_hwpx_extract.assert_not_called()

    @patch("cloud_agent.parser.requests.get")
    def test_parse_attachment_from_url_network_failure_returns_empty(
        self,
        mock_get: MagicMock,
    ) -> None:
        mock_get.side_effect = requests.ConnectionError("connection reset")
        result = parser.parse_attachment_from_url("https://example.go.kr/file.pdf")
        assert result == ""
