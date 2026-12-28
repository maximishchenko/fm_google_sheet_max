"""Тесты авторизованного доступа к Google-таблицам."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

from google_sheet_max.sheets_client import ServiceAccountSheets, _UrllibRequest
from google_sheet_max.tasks_report import TaskSheet
from google_sheet_max.waybill import TripSheet

from .test_google_sheet_max import FakeResponse

SHEET_URL = "https://docs.google.com/spreadsheets/d/ABC_123/edit?gid=42#gid=42"

META = {
    "sheets": [
        {"properties": {"sheetId": 0, "title": "Первый"}},
        {"properties": {"sheetId": 42, "title": "Рейсы"}},
    ]
}

VALUES = {
    "values": [
        ["№ заказа", "Клиент"],
        ["1", "Иван"],
    ]
}


class FakeCredentials:
    """Подделка учётных данных google-auth."""

    def __init__(self, valid: bool = True) -> None:
        self.valid = valid
        self.token = "token-123"
        self.refreshed = False

    def refresh(self, request: Any) -> None:
        del request
        self.refreshed = True
        self.valid = True
        self.token = "token-123"


def fake_urlopen(
    request: Any, timeout: float | None = None
) -> FakeResponse:
    """Раздаёт метаданные таблицы и значения листа по URL запроса."""
    del timeout
    url = request.full_url
    if "spreadsheets/ABC_123/values/" in url:
        assert request.headers["Authorization"] == "Bearer token-123"
        body = json.dumps(VALUES, ensure_ascii=False).encode("utf-8")
    else:
        body = json.dumps(META, ensure_ascii=False).encode("utf-8")
    return FakeResponse(body=body)


def make_client(credentials: FakeCredentials) -> ServiceAccountSheets:
    """Создаёт клиента с подменёнными учётными данными."""
    with mock.patch(
        "google_sheet_max.sheets_client.Credentials"
    ) as credentials_cls:
        credentials_cls.from_service_account_file.return_value = credentials
        return ServiceAccountSheets("key.json")


class UrllibRequestTest(unittest.TestCase):
    def test_success_response(self) -> None:
        with mock.patch(
            "urllib.request.urlopen",
            return_value=FakeResponse(body=b"ok", status=200),
        ) as urlopen:
            request = _UrllibRequest()
            with request("http://example.com", method="POST", body=b"x") as response:  # noqa: E501
                self.assertEqual(response.status, 200)
                self.assertEqual(response.data, b"ok")
        urlopen.assert_called_once()

    def test_http_error_response(self) -> None:
        error = urllib.error.HTTPError(
            "http://example.com",
            500,
            "boom",
            hdrs=Message(),
            fp=io.BytesIO(b"bad"),
        )
        with mock.patch("urllib.request.urlopen", side_effect=error):
            response = _UrllibRequest()("http://example.com")
        self.assertEqual(response.status, 500)
        self.assertEqual(response.data, b"bad")


class ServiceAccountSheetsTest(unittest.TestCase):
    def test_read_csv_by_gid(self) -> None:
        client = make_client(FakeCredentials())
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text = client.read_csv("ABC_123", 42)
        self.assertEqual(text, "№ заказа,Клиент\n1,Иван\n")

    def test_read_csv_default_gid(self) -> None:
        client = make_client(FakeCredentials())
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text = client.read_csv("ABC_123")
        self.assertEqual(text, "№ заказа,Клиент\n1,Иван\n")

    def test_refreshes_expired_token(self) -> None:
        credentials = FakeCredentials(valid=False)
        client = make_client(credentials)
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            text = client.read_csv("ABC_123", 42)
        self.assertTrue(credentials.refreshed)
        self.assertIn("Иван", text)

    def test_missing_gid_raises(self) -> None:
        client = make_client(FakeCredentials())
        with (
            mock.patch("urllib.request.urlopen", side_effect=fake_urlopen),
            self.assertRaises(ValueError),
        ):
            client.read_csv("ABC_123", 7)


class SheetServiceAccountTest(unittest.TestCase):
    def test_task_sheet_reads_via_service_account(self) -> None:
        sheet = TaskSheet(SHEET_URL, service_account="key.json")
        self.assertTrue(sheet.csv_url is not None)
        with mock.patch(
            "google_sheet_max.tasks_report.ServiceAccountSheets"
        ) as client_cls:
            client_cls.return_value.read_csv.return_value = (
                "№ заявки,Клиент\nЗ-1,Иван\n"
            )
            header, rows = sheet.load_rows()
        client_cls.return_value.read_csv.assert_called_once_with("ABC_123", 42)
        self.assertEqual(header, ["№ заявки", "Клиент"])
        self.assertEqual(rows, [["З-1", "Иван"]])

    def test_task_sheet_bad_url_raises(self) -> None:
        with self.assertRaises(ValueError):
            TaskSheet("https://example.com/nope", service_account="k.json")

    def test_task_sheet_no_source_raises(self) -> None:
        sheet = TaskSheet(SHEET_URL)
        sheet._service_account = Path("key.json")
        sheet._spreadsheet_id = None
        with self.assertRaises(ValueError):
            sheet._read_csv_text()

    def test_trip_sheet_reads_via_service_account(self) -> None:
        sheet = TripSheet(SHEET_URL, service_account="key.json")
        with mock.patch(
            "google_sheet_max.waybill.ServiceAccountSheets"
        ) as client_cls:
            client_cls.return_value.read_csv.return_value = "a,b\n"
            text = sheet.read_csv_text()
        client_cls.return_value.read_csv.assert_called_once_with("ABC_123", 42)
        self.assertEqual(text, "a,b\n")

    def test_trip_sheet_bad_url_raises(self) -> None:
        with self.assertRaises(ValueError):
            TripSheet("https://example.com/nope", service_account="k.json")


if __name__ == "__main__":
    unittest.main()
