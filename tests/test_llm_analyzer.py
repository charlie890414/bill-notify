"""Tests for Codex bill analysis and its SDK contract."""

import json
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from openai_codex import ApprovalMode, ExternalMessage, Sandbox
from openai_codex.types import TurnStatus

from bill_notify.llm_analyzer import LLMAnalyzer


@pytest.fixture
def codex_sdk():
    with patch("bill_notify.llm_analyzer.AsyncCodex") as client:
        codex = client.return_value.__aenter__.return_value
        codex.thread_start = AsyncMock()
        thread = codex.thread_start.return_value
        thread.run.return_value.status = TurnStatus.completed
        yield client, codex, thread


@pytest.mark.asyncio
async def test_analyze_pdf_success(codex_sdk):
    client, codex, thread = codex_sdk
    thread.run.return_value.final_response = "DUE_DATE: 2025-03-15\nSUMMARY: 測試帳單\nAMOUNT: NT$ 100"

    result = await LLMAnalyzer(model="test-model").analyze_pdf("金額：100", "測試信件")

    assert result.status == "success"
    assert result.bill is not None
    assert result.bill.due_date == date(2025, 3, 15)
    assert result.bill.summary == "測試帳單"
    assert result.bill.amount == "NT$ 100"

    (config,), _ = client.call_args
    assert "features.shell_tool=false" in config.config_overrides
    options = codex.thread_start.await_args.kwargs
    assert options["ephemeral"] is True
    assert options["approval_mode"] == ApprovalMode.deny_all
    assert options["sandbox"] == Sandbox.read_only
    assert options["model"] == "test-model"
    assert "115年05月台電電費" in options["developer_instructions"]
    assert "Normalize the summary into a stable bill title" in options["developer_instructions"]
    (document,) = thread.run.await_args.args
    assert isinstance(document, ExternalMessage)
    assert json.loads(document.content) == {
        "email_subject": "測試信件",
        "pdf_text": "金額：100",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "status"),
    [
        ("DUE_DATE: NOT_BILL\nSUMMARY:\nAMOUNT:", "not_bill"),
        ("DUE_DATE: EXTRACTION_FAILED\nSUMMARY:\nAMOUNT:", "failed"),
        ("DUE_DATE: invalid", "failed"),
        ("unstructured response", "failed"),
        ("", "failed"),
    ],
)
async def test_analyze_pdf_status(codex_sdk, response, status):
    _, codex, thread = codex_sdk
    thread.run.return_value.final_response = response
    result = await LLMAnalyzer().analyze_pdf("document")
    assert result.status == status
    assert result.bill is None
    assert codex.thread_start.await_args.kwargs["model"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exception", "error"),
    [
        (TimeoutError(), "Codex analysis timed out"),
        (RuntimeError("provider error"), "Codex SDK analysis failed"),
    ],
)
async def test_codex_sdk_failure(codex_sdk, exception, error):
    client, _, thread = codex_sdk
    thread.run.side_effect = exception
    result = await LLMAnalyzer().analyze_pdf("document")
    assert result.status == "failed"
    assert error in result.error
    client.return_value.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    "text", ["2025-03-15", "2025/03/15", "March 15, 2025", "15 March 2025"]
)
def test_date_parsing(text):
    assert LLMAnalyzer()._extract_date_from_text(text) == date(2025, 3, 15)


@pytest.mark.asyncio
async def test_session_reuses_client_with_a_new_thread_per_bill(codex_sdk):
    client, codex, thread = codex_sdk
    thread.run.return_value.final_response = "DUE_DATE: NOT_BILL"
    analyzer = LLMAnalyzer()

    async with analyzer.session():
        client.assert_not_called()
        await analyzer.analyze_pdf("first bill")
        await analyzer.analyze_pdf("second bill")

    client.assert_called_once()
    assert codex.thread_start.await_count == 2
    client.return_value.__aexit__.assert_awaited_once()
