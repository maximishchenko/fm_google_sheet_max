"""Авторизованное чтение Google-таблиц через сервисный аккаунт.

Используется, когда доступ к таблице закрыт и публичный экспорт CSV
недоступен. Ключ сервисного аккаунта (JSON) выдаётся в Google Cloud
Console, а сам аккаунт добавляется в таблицу как читатель по email
из поля ``client_email`` ключа.
"""

from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from google.oauth2.service_account import Credentials

_API_BASE = "https://sheets.googleapis.com/v4/"
_SCOPES = ("https://www.googleapis.com/auth/spreadsheets.readonly",)


class _UrllibRequest:
    """Адаптер транспорта google-auth поверх стандартного urllib.

    google-auth ожидает объект, вызываемый как requests-запрос и
    возвращающий ответ с атрибутами ``status`` и ``data``.
    """

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> _UrllibResponse:
        """Выполняет HTTP-запрос и возвращает обёртку над ответом."""
        del kwargs
        request = urllib.request.Request(
            url, data=body, headers=dict(headers or {}), method=method
        )
        try:
            with urllib.request.urlopen(  # nosec B310
                request, timeout=timeout
            ) as response:
                return _UrllibResponse(response.status, response.read())
        except urllib.error.HTTPError as exc:
            return _UrllibResponse(exc.code, exc.read())


class _UrllibResponse:
    """Минимальный интерфейс ответа, ожидаемый google-auth."""

    def __init__(self, status: int, data: bytes) -> None:
        self.status = status
        self.data = data

    def __enter__(self) -> _UrllibResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class ServiceAccountSheets:
    """Клиент Google Sheets API, авторизованный сервисным ключом."""

    def __init__(self, key_file: str | Path) -> None:
        """Создаёт клиента по JSON-файлу ключа сервисного аккаунта."""
        self._credentials: Credentials = Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
            str(key_file), scopes=_SCOPES
        )

    def _access_token(self) -> str:
        if not self._credentials.valid:
            self._credentials.refresh(_UrllibRequest())  # type: ignore[no-untyped-call]
        return str(self._credentials.token)

    def _get_json(self, path: str) -> Any:
        request = urllib.request.Request(
            f"{_API_BASE}{path}",
            headers={"Authorization": f"Bearer {self._access_token()}"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
            return json.loads(response.read().decode("utf-8"))

    def _sheet_title(self, spreadsheet_id: str, gid: int) -> str:
        """Возвращает название листа по его gid."""
        meta = self._get_json(
            f"spreadsheets/{spreadsheet_id}?fields=sheets.properties"
        )
        for sheet in meta["sheets"]:
            props = sheet["properties"]
            if props["sheetId"] == gid:
                return str(props["title"])
        msg = f"в таблице нет листа с gid={gid}"
        raise ValueError(msg)

    def read_csv(self, spreadsheet_id: str, gid: int = 0) -> str:
        """Возвращает содержимое листа в формате CSV."""
        title = self._sheet_title(spreadsheet_id, gid)
        quoted = urllib.parse.quote(title, safe="")
        values = self._get_json(
            f"spreadsheets/{spreadsheet_id}/values/{quoted}"
        )["values"]
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator="\n").writerows(values)
        return buffer.getvalue()
