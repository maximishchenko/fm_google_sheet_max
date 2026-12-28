"""Рассылка путевого листа в MAX без изменения даты в таблице."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

from google_sheet_max.main import create_bot, load_config
from google_sheet_max.max_bot import MaxApiError
from google_sheet_max.sheets_client import ServiceAccountSheets
from google_sheet_max.state_store import SentTasksStore
from google_sheet_max.tasks_report import parse_date

if sys.platform == "win32":
    cast("Any", sys.stdout).reconfigure(encoding="utf-8")

STATE_PATH = Path.cwd() / "sent_waybill.json"
DEFAULT_CONFIG_PATH = Path.cwd() / "config.json"

# ошибки, при которых таблицу или отправку просто пропускаем
RECOVERABLE_ERRORS = (OSError, ValueError, urllib.error.URLError, MaxApiError)

_HEADER = "№ заказа / ПЗ"
_RESULT = "Итог доставки"
_DONE = "Выполнена"
_SPREADSHEET_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")
_GID_RE = re.compile(r"[#?&]gid=(\d+)")
_ORDER_NUM_RE = re.compile(r"№\s*([\w-]+)")
_ORDER_PZ_RE = re.compile(r"ПЗ\s*(\d+)")


@dataclass
class WaybillEntry:
    """Одна остановка путевого листа — строка рейса."""

    order: str
    client: str
    phone: str
    cargo: str
    tech: str
    time: str
    comment: str
    amount: str

    @property
    def key(self) -> str:
        """Уникальный ключ строки для дедупликации отправленных."""
        return f"{self.order}|{self.time}"


class TripSheet:
    """Источник CSV для рейсов и заборов."""

    def __init__(
        self,
        url: str,
        local_csv_path: Path | None = None,
        service_account: str | Path | None = None,
    ) -> None:
        """Создаёт лист по ссылке или по локальному CSV-файлу.

        Если задан ``service_account`` (JSON-ключ сервисного аккаунта
        Google), данные читаются через Sheets API с авторизацией.
        """
        self.url = url
        self.csv_url = None if local_csv_path else self._build_csv_url(url)
        self._local_csv_path = local_csv_path
        self._service_account = (
            None if service_account is None else Path(service_account)
        )

    @staticmethod
    def spreadsheet_id(url: str) -> str:
        """Извлекает ID таблицы из ссылки Google Sheets."""
        match = _SPREADSHEET_RE.search(url)
        if not match:
            msg = f"не удалось извлечь ID таблицы из ссылки: {url}"
            raise ValueError(msg)
        return match.group(1)

    @staticmethod
    def gid(url: str) -> int:
        """Извлекает gid листа из ссылки Google Sheets."""
        match = _GID_RE.search(url)
        return int(match.group(1)) if match else 0

    @classmethod
    def _build_csv_url(cls, url: str) -> str:
        spreadsheet = cls.spreadsheet_id(url)
        return (
            f"https://docs.google.com/spreadsheets/d/{spreadsheet}"
            f"/export?format=csv&gid={cls.gid(url)}"
        )

    def read_csv_text(self) -> str:
        """Загружает CSV рейса."""
        if self._local_csv_path is not None:
            return self._local_csv_path.read_text(encoding="utf-8-sig")
        if self._service_account is not None:
            return ServiceAccountSheets(self._service_account).read_csv(
                self.spreadsheet_id(self.url), self.gid(self.url)
            )
        if self.csv_url is None:
            msg = "не задан источник данных таблицы"
            raise ValueError(msg)
        request = urllib.request.Request(
            self.csv_url,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
            text: str = response.read().decode("utf-8-sig")
            return text


class WaybillSheet(TripSheet):
    """Путевой лист."""

    @classmethod
    def from_csv_file(cls, csv_path: str) -> WaybillSheet:
        """Создаёт лист, читаемый из локального CSV-файла (режим отладки)."""
        return cls(csv_path, local_csv_path=Path(csv_path))

    def load_rows(self) -> tuple[list[str], list[list[str]]]:
        """Читает лист и возвращает заголовки и строки данных."""
        rows = list(csv.reader(io.StringIO(self.read_csv_text())))
        # заголовки — строка, начинающаяся с колонки «№ заказа / ПЗ»
        for i, row in enumerate(rows):
            if row and row[0].strip() == _HEADER:
                return row, rows[i + 1 :]
        msg = f"не найдена строка заголовков («{_HEADER}»)"
        raise ValueError(msg)

    def trip_date(self) -> date | None:
        """Возвращает дату рейса из ячейки B2 таблицы."""
        rows = list(csv.reader(io.StringIO(self.read_csv_text())))
        if len(rows) < 2 or len(rows[1]) < 2:
            return None
        return parse_date(rows[1][1])

    @staticmethod
    def _order_signature(order: str) -> str:
        r"""Нормализует номер заказа из журнала или блока итогов.

        Форматы записи отличаются: «№ A\nПЗ 1» в журнале и
        «№ A / ПЗ 1» в итогах доставки. Сравниваем пару номер + ПЗ.
        """
        num = _ORDER_NUM_RE.search(order)
        pz = _ORDER_PZ_RE.search(order)
        return "{}|{}".format(
            num.group(1).lower() if num else "",
            pz.group(1) if pz else "",
        )

    @classmethod
    def _completed_orders(
        cls, header: list[str], rows: list[list[str]]
    ) -> set[str]:
        """Собирает заказы с итогом «Выполнена» из блока итогов доставки.

        Блок итогов — вторые вхождения колонок «№ заказа / ПЗ» и
        «Итог доставки»; без него считаем, что выполненных заказов нет.
        """
        order_cols = [
            i for i, name in enumerate(header) if name.strip() == _HEADER
        ]
        result_cols = [
            i for i, name in enumerate(header) if name.strip() == _RESULT
        ]
        if len(order_cols) < 2 or len(result_cols) < 2:
            return set()
        order_col, result_col = order_cols[1], result_cols[1]
        completed = set()
        for row in rows:
            if len(row) <= result_col or row[result_col].strip() != _DONE:
                continue
            if len(row) <= order_col:
                continue
            signature = cls._order_signature(row[order_col])
            if signature != "|":
                completed.add(signature)
        return completed

    @staticmethod
    def _scheduled_entries(
        header: list[str], rows: list[list[str]], target: date
    ) -> list[WaybillEntry]:
        """Читает сохранённые остановки независимо от выбранной даты B2."""
        day = header.index("Дата рейса")
        data = header.index("Данные бланка")
        completed = WaybillSheet._completed_orders(header, rows)
        entries = []
        for row in rows:
            if len(row) <= day or not row[day].strip():
                continue
            scheduled = parse_date(row[day])
            if scheduled is None:
                raise ValueError("Неверная дата рейса в журнале")
            if scheduled != target:
                continue
            fields = json.loads(row[data] if len(row) > data else "")
            if (
                not isinstance(fields, list)
                or len(fields) not in (7, 8)
                or not fields[0]
            ):
                raise ValueError("Неверный формат данных бланка")
            # В журнале сумма предшествует необязательному комментарию.
            values = [str(x).strip() if x is not None else "" for x in fields]
            if WaybillSheet._order_signature(values[0]) in completed:
                continue
            entries.append(
                WaybillEntry(
                    order=values[0],
                    client=values[1],
                    phone=values[2],
                    cargo=values[3],
                    tech=values[4],
                    time=values[5],
                    comment=values[7] if len(values) == 8 else "",
                    amount=values[6],
                ),
            )
        return sorted(entries, key=lambda entry: entry.time.zfill(5))

    def find_entries(self, target: date | None = None) -> list[WaybillEntry]:
        """Читает журнал по дате или видимый блок без фильтра."""
        header, rows = self.load_rows()
        if target is not None:
            return self._scheduled_entries(header, rows, target)
        # первое вхождение имени: в правом блоке имена колонок повторяются
        col = {}
        for i, name in enumerate(header):
            name = name.strip()
            if name and name not in col:
                col[name] = i

        def cell(row: list[str], name: str) -> str:
            idx = col.get(name)
            if idx is None or idx >= len(row):
                return ""
            return row[idx].strip()

        entries = []
        for row in rows:
            order = cell(row, _HEADER)
            if not order:
                continue
            if cell(row, _RESULT) == _DONE:
                continue
            entries.append(
                WaybillEntry(
                    order=order,
                    client=cell(row, "Клиент / поставщик · адрес"),
                    phone=cell(row, "Телефон"),
                    cargo=cell(row, "Груз / расходники"),
                    tech=cell(row, "Техника"),
                    time=cell(row, "Время заезда"),
                    comment=cell(row, "Комментарий"),
                    amount=cell(row, "К оплате · товар + техника, ₽"),
                ),
            )
        return entries


class WaybillReport:
    """Текстовый отчёт по строкам путевого листа."""

    def __init__(
        self,
        trip_date: date,
        entries: list[WaybillEntry],
        title: str = "🚚 Путевой лист",
    ) -> None:
        """Создаёт отчёт по рейсу на указанную дату."""
        self.trip_date = trip_date
        self.entries = list(entries)
        self.title = title

    def build(self) -> str:
        """Формирует текст отчёта."""
        lines = [
            f"{self.title} на {self.trip_date.strftime('%d.%m.%Y')}",
            "=" * 50,
        ]
        if not self.entries:
            lines.append("На эту дату рейсов не запланировано.")
            return "\n".join(lines)
        lines.append(f"Всего остановок: {len(self.entries)}")
        for number, entry in enumerate(self.entries, start=1):
            lines.append("")
            order = entry.order.replace("\n", " · ")
            lines.append(f"{number}. [{order}] {entry.time}")
            client = entry.client.replace("\n", " — ")
            lines.append(f"   Клиент: {client}")
            lines.append(f"   Телефон: {entry.phone}")
            if entry.cargo:
                cargo = entry.cargo.replace("\n", "; ")
                lines.append(f"   Груз: {cargo}")
            if entry.tech and entry.tech != "Нет техники":
                lines.append(f"   Техника: {entry.tech}")
            if entry.comment:
                lines.append(f"   Комментарий: {entry.comment}")
            if entry.amount and entry.amount not in {"0", "0,00"}:
                lines.append(f"   К оплате: {entry.amount} ₽")
        return "\n".join(lines)

    def __str__(self) -> str:
        """Возвращает текст отчёта."""
        return self.build()


def parse_args(
    args: Sequence[str] | None = None,
    *,
    prog: str = "google_sheet_max.waybill",
    default_date: str = "завтра",
) -> argparse.Namespace:
    """Возвращает разобранные аргументы командной строки."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Отправляет рейс на выбранную дату в MAX.",
    )
    parser.add_argument(
        "csv",
        type=Path,
        nargs="?",
        default=None,
        help="локальный CSV-файл для вывода рейса без отправки",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=(
            f"путь к файлу конфигурации (по умолчанию: {DEFAULT_CONFIG_PATH})"
        ),
    )
    parser.add_argument(
        "--date",
        type=str,
        default=None,
        help=f"дата рейса в формате ДД.ММ.ГГГГ (по умолчанию: {default_date})",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="только вывести отчёт"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "отправить все строки рейса на дату заново, "
            "игнорируя отправленные ранее уведомления"
        ),
    )
    return parser.parse_args(args)


def resolve_trip_date(value: str | None) -> date:
    """Возвращает дату рейса: из аргумента или завтрашнее число."""
    if value is None:
        return date.today() + timedelta(days=1)
    trip_date = parse_date(value)
    if trip_date is None:
        msg = f"не удалось разобрать дату рейса: {value}"
        raise ValueError(msg)
    return trip_date


def main() -> None:
    """Точка входа."""
    args = parse_args()
    trip_date = resolve_trip_date(args.date)

    if args.csv is not None:
        sheet = WaybillSheet.from_csv_file(str(args.csv))
        print(WaybillReport(trip_date, sheet.find_entries(trip_date)))
        return

    config = load_config(args.config)
    waybill = config.get("waybill")
    if not waybill:
        print("В config.json не задана секция путевого листа (waybill).")
        sys.exit(1)

    url = str(waybill.get("url", ""))
    chat_ids = [str(chat_id) for chat_id in waybill.get("chat_ids", [])]
    print(f"Путевой лист: {url}")

    try:
        sheet = WaybillSheet(
            url, service_account=config.get("service_account_file")
        )
        entries = sheet.find_entries(trip_date)
    except RECOVERABLE_ERRORS as exc:
        print(f"Не удалось загрузить таблицу: {exc}")
        sys.exit(1)
    print(WaybillReport(trip_date, entries))

    if args.dry_run:
        return
    bot = create_bot(config)
    if bot is None:
        print("Токен бота не задан — сообщения не отправлены.")
        return
    if sheet.csv_url is None:
        return

    state = SentTasksStore(STATE_PATH, date.today())
    sheet_key = f"{sheet.csv_url}|{trip_date.isoformat()}"
    for chat_id in chat_ids:
        if args.force:
            new_entries = entries
        else:
            new_entries = state.filter_new(sheet_key, chat_id, entries)
        if not new_entries:
            print(f"Чат {chat_id}: новых строк нет, не отправляю.")
            continue
        report = WaybillReport(trip_date, new_entries).build()
        try:
            bot.send_message(chat_id, report)
        except RECOVERABLE_ERRORS as exc:
            print(f"Не удалось отправить в чат {chat_id}: {exc}")
            continue
        if not args.force:
            state.mark_sent(sheet_key, chat_id, new_entries)
            # сохраняем сразу, чтобы при падении или параллельном запуске
            # по расписанию рассылка не дублировалась
            state.save()
        print(f"Чат {chat_id}: отправлено {len(new_entries)} строк.")

    state.save()


if __name__ == "__main__":
    main()
