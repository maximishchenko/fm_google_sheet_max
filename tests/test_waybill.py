"""Тесты модуля путевого листа google_sheet_max.waybill."""

from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from google_sheet_max import waybill
from google_sheet_max.max_bot import MaxApiError
from google_sheet_max.waybill import (
    WaybillEntry,
    WaybillReport,
    WaybillSheet,
    resolve_trip_date,
)

from .test_google_sheet_max import FakeResponse

TOMORROW = date.today() + timedelta(days=1)
TOMORROW_STR = TOMORROW.strftime("%d.%m.%Y")

SHEET_URL = "https://docs.google.com/spreadsheets/d/ABC_123/edit?gid=42#gid=42"

WAYBILL_HEADER = [
    "№ заказа / ПЗ",
    "Клиент / поставщик · адрес",
    "Телефон",
    "Груз / расходники",
    "Техника",
    "Время заезда",
    "Комментарий",
    "К оплате · товар + техника, ₽",
    "Итог доставки",
    "Комментарий / остаток",
    "Клиент",
]

WAYBILL_ROW = [
    "№ MV3_26_4\nПЗ 447",
    "Иванова Анна\nМВ, Тургеньева 74",
    "8-900",
    "нет",
    "Нет техники",
    "10:00",
    "позвонить заранее",
    "202 000,00",
    "Выполнена",
    "",
    "дублирующий блок",
]

ENTRY_KWARGS = {
    "order": "№ 1\nПЗ 1",
    "client": "Иванова Анна\nМВ, Тургеньева 74",
    "phone": "8-900",
    "cargo": "нет",
    "tech": "Нет техники",
    "time": "10:00",
    "comment": "позвонить",
    "amount": "202 000,00",
}


def make_entry(**overrides: Any) -> WaybillEntry:
    """Создаёт тестовую строку рейса с переопределяемыми полями."""
    fields = dict(ENTRY_KWARGS)
    fields.update(overrides)
    return WaybillEntry(**fields)


def write_waybill_csv(path: Path, rows: list[list[str]]) -> None:
    """Пишет CSV-файл путевого листа с датой рейса и заголовками."""
    lines = [
        "Путевой лист",
        f"Дата рейса,{TOMORROW_STR}",
        "Обновляется рейс",
    ]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(WAYBILL_HEADER)
    for row in rows:
        writer.writerow(row)
    lines.append(buffer.getvalue().rstrip("\n"))
    path.write_text("\n".join(lines), encoding="utf-8-sig")


class TestWaybillEntry(unittest.TestCase):
    """Тесты модели строки путевого листа."""

    def test_key(self) -> None:
        entry = make_entry()
        self.assertEqual(entry.key, "№ 1\nПЗ 1|10:00")


class TestWaybillSheet(unittest.TestCase):
    """Тесты чтения листа путевого листа."""

    def test_spreadsheet_id(self) -> None:
        self.assertEqual(WaybillSheet.spreadsheet_id(SHEET_URL), "ABC_123")

    def test_spreadsheet_id_invalid(self) -> None:
        with self.assertRaises(ValueError):
            WaybillSheet.spreadsheet_id("https://example.com/not-a-sheet")

    def test_gid(self) -> None:
        self.assertEqual(WaybillSheet.gid(SHEET_URL), 42)
        url = "https://docs.google.com/spreadsheets/d/ABC_123/edit"
        self.assertEqual(WaybillSheet.gid(url), 0)

    def test_build_csv_url(self) -> None:
        sheet = WaybillSheet(SHEET_URL)
        self.assertEqual(
            sheet.csv_url,
            "https://docs.google.com/spreadsheets/d/ABC_123"
            "/export?format=csv&gid=42",
        )

    def test_read_csv_text_without_source(self) -> None:
        sheet = WaybillSheet.from_csv_file("x.csv")
        sheet._local_csv_path = None
        with self.assertRaises(ValueError):
            sheet.read_csv_text()

    def test_load_rows_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.csv"
            write_waybill_csv(path, [WAYBILL_ROW])
            sheet = WaybillSheet.from_csv_file(str(path))
            header, rows = sheet.load_rows()
        self.assertEqual(header[0], "№ заказа / ПЗ")
        self.assertEqual(len(rows), 1)

    def test_load_rows_header_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.csv"
            path.write_text("a,b\n1,2\n", encoding="utf-8")
            sheet = WaybillSheet.from_csv_file(str(path))
            with self.assertRaises(ValueError):
                sheet.load_rows()

    def test_trip_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.csv"
            write_waybill_csv(path, [])
            sheet = WaybillSheet.from_csv_file(str(path))
            self.assertEqual(sheet.trip_date(), TOMORROW)

    def test_trip_date_short_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.csv"
            path.write_text("одна строка\n", encoding="utf-8")
            sheet = WaybillSheet.from_csv_file(str(path))
            self.assertIsNone(sheet.trip_date())

    def test_find_entries(self) -> None:
        rows = [
            [*WAYBILL_ROW[:8], "", *WAYBILL_ROW[9:]],
            ["", "пустая строка"],
            ["№ 2", "Петров", "8-901", "", "", "12:00", "", "0,00"],
            ["№ 3", "короткая строка"],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.csv"
            write_waybill_csv(path, rows)
            entries = WaybillSheet.from_csv_file(str(path)).find_entries()
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0].order, "№ MV3_26_4\nПЗ 447")
        self.assertEqual(entries[0].client, "Иванова Анна\nМВ, Тургеньева 74")
        self.assertEqual(entries[0].amount, "202 000,00")
        self.assertEqual(entries[1].cargo, "")
        self.assertEqual(entries[1].comment, "")
        self.assertEqual(entries[2].time, "")

    def test_load_rows_from_network(self) -> None:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(WAYBILL_HEADER)
        writer.writerow(WAYBILL_ROW)
        csv_text = "Название\n" + buffer.getvalue()
        response = FakeResponse(csv_text.encode("utf-8-sig"))
        with mock.patch(
            "urllib.request.urlopen", return_value=response
        ) as urlopen:
            sheet = WaybillSheet(SHEET_URL)
            _header, rows = sheet.load_rows()
        urlopen.assert_called_once()
        self.assertEqual(len(rows), 1)


class TestWaybillReport(unittest.TestCase):
    """Тесты построения текстового отчёта путевого листа."""

    def test_empty(self) -> None:
        text = WaybillReport(TOMORROW, []).build()
        self.assertIn("На эту дату рейсов не запланировано.", text)
        self.assertIn("🚚 Путевой лист на " + TOMORROW_STR, text)

    def test_with_entries(self) -> None:
        entries = [
            make_entry(),
            make_entry(
                order="№ 2",
                time="12:00",
                cargo="",
                tech="Бетономешалка",
                comment="",
                amount="0,00",
            ),
        ]
        text = str(WaybillReport(TOMORROW, entries))
        self.assertIn("Всего остановок: 2", text)
        self.assertIn("1. [№ 1 · ПЗ 1] 10:00", text)
        self.assertIn("Клиент: Иванова Анна — МВ, Тургеньева 74", text)
        self.assertIn("Груз: нет", text)
        self.assertIn("К оплате: 202 000,00 ₽", text)
        # техника «Нет техники», нулевая сумма и пустые поля не выводятся
        self.assertNotIn("Техника: Нет техники", text)
        self.assertNotIn("К оплате: 0,00", text)
        self.assertIn("Техника: Бетономешалка", text)
        self.assertEqual(text.count("Комментарий:"), 1)


class TestResolveTripDate(unittest.TestCase):
    """Тесты выбора даты рейса."""

    def test_default_tomorrow(self) -> None:
        self.assertEqual(resolve_trip_date(None), TOMORROW)

    def test_from_string(self) -> None:
        self.assertEqual(resolve_trip_date("10.12.2026"), date(2026, 12, 10))

    def test_invalid(self) -> None:
        with self.assertRaises(ValueError):
            resolve_trip_date("завтра")


class TestWaybillMain(unittest.TestCase):
    """Тесты оркестрации в модуле waybill."""

    def run_main(
        self,
        tmp: str,
        config: dict[str, Any],
        sheet: mock.Mock | None = None,
        env_token: str | None = None,
        argv: list[str] | None = None,
        send_side_effect: object = None,
        no_bot: bool = False,
    ) -> tuple[str, mock.Mock]:
        """Запускает waybill.main() с конфигом во временном каталоге."""
        config_path = Path(tmp) / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        state_path = Path(tmp) / "sent.json"
        env = {"MAX_BOT_TOKEN": env_token} if env_token else {}
        out = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(waybill, "STATE_PATH", state_path)
            )
            stack.enter_context(
                mock.patch.object(
                    sys,
                    "argv",
                    argv or ["waybill", "--config", str(config_path)],
                )
            )
            stack.enter_context(mock.patch.dict("os.environ", env, clear=True))
            bot_cls = stack.enter_context(
                mock.patch.object(waybill, "create_bot")
            )
            if no_bot:
                bot_cls.return_value = None
            if send_side_effect is not None:
                send_mock = bot_cls.return_value.send_message
                send_mock.side_effect = send_side_effect
            if sheet is not None:
                stack.enter_context(
                    mock.patch.object(
                        waybill, "WaybillSheet", return_value=sheet
                    )
                )
            self.exit_code = None
            try:
                with redirect_stdout(out):
                    waybill.main()
            except SystemExit as exc:
                self.exit_code = exc.code
        return out.getvalue(), bot_cls

    def make_sheet(self, entries: list[WaybillEntry]) -> mock.Mock:
        """Создаёт мок листа путевого листа с заданными строками."""
        sheet = mock.Mock()
        sheet.csv_url = "sheet-url"
        sheet.find_entries.return_value = entries
        return sheet

    def config(self, **overrides: Any) -> dict[str, Any]:
        waybill_config: dict[str, Any] = {
            "url": "u",
            "chat_ids": ["1"],
        }
        waybill_config.update(overrides)
        return {"waybill": waybill_config}

    def test_parse_args(self) -> None:
        args = waybill.parse_args(["sheet.csv", "--config", "c.json"])
        self.assertEqual(args.csv, Path("sheet.csv"))
        self.assertEqual(args.config, Path("c.json"))
        self.assertIsNone(args.date)

    def test_parse_args_defaults(self) -> None:
        args = waybill.parse_args([])
        self.assertIsNone(args.csv)
        self.assertEqual(args.config, waybill.DEFAULT_CONFIG_PATH)

    def test_local_csv_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.csv"
            fields = [*WAYBILL_ROW[:6], 100, "тест"]
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["Дата рейса", "01.01.2000"])
                writer.writerow(
                    ["№ заказа / ПЗ", "Дата рейса", "Данные бланка"]
                )
                writer.writerow(
                    ["чужой заказ", TOMORROW_STR, json.dumps(fields)]
                )
            out = io.StringIO()
            with (
                mock.patch.object(
                    sys, "argv", ["waybill", str(path), "--date", TOMORROW_STR]
                ),
                redirect_stdout(out),
            ):
                waybill.main()
        self.assertIn("1. [№ MV3_26_4 · ПЗ 447] 10:00", out.getvalue())

    def test_schedule(self) -> None:
        sheet = WaybillSheet(SHEET_URL)
        header = ["Дата рейса", "Данные бланка"]
        rows = [
            [],
            ["01.01.2000", "bad"],
            [TOMORROW_STR, json.dumps(["A", "", "", "", "", "12:00", 0])],
            [TOMORROW_STR, json.dumps(["B", "", "", "", "", "9:00", 1, "X"])],
        ]
        with mock.patch.object(
            sheet, "load_rows", return_value=(header, rows)
        ):
            entries = sheet.find_entries(TOMORROW)
            self.assertEqual([x.order for x in entries], ["B", "A"])
            self.assertEqual(entries[0].comment, "X")
            self.assertEqual(entries[0].amount, "1")
            self.assertEqual(entries[1].comment, "")
            self.assertEqual(sheet.find_entries(date(2001, 1, 1)), [])
            for invalid in [["bad"], [TOMORROW_STR, "[]"], [TOMORROW_STR]]:
                rows[:] = [invalid]
                with self.assertRaises(ValueError):
                    sheet.find_entries(TOMORROW)

    def test_schedule_skips_completed_orders(self) -> None:
        header = [
            "№ заказа / ПЗ",  # видимый блок
            "Итог доставки",  # видимый блок
            "№ заказа / ПЗ",  # блок итогов
            "Итог доставки",  # блок итогов
            "Дата рейса",
            "Данные бланка",
        ]

        def journal_row(order: str, day: str = TOMORROW_STR) -> list[str]:
            fields = json.dumps([order, "клиент"] + [""] * 5)
            return ["", "", "", "", day, fields]

        rows = [
            # итоги: A выполнен (другой формат записи номера), B в переносе
            ["", "", "№ A / ПЗ 1", "Выполнена", "", ""],
            ["", "", "№ B / ПЗ 2", "Перенос", "", ""],
            ["", "", "", "Выполнена", "", ""],  # без номера заказа
            journal_row("№ A\nПЗ 1"),
            journal_row("№ B\nПЗ 2"),
            journal_row("№ C\nПЗ 3"),
        ]
        sheet = WaybillSheet(SHEET_URL)
        with mock.patch.object(
            sheet, "load_rows", return_value=(header, rows)
        ):
            entries = sheet.find_entries(TOMORROW)
        self.assertEqual(
            [x.order for x in entries], ["№ B\nПЗ 2", "№ C\nПЗ 3"]
        )

    def test_completed_order_row_without_number(self) -> None:
        header = [
            "Итог доставки",
            "Итог доставки",
            "№ заказа / ПЗ",
            "№ заказа / ПЗ",
            "Дата рейса",
            "Данные бланка",
        ]
        rows = [["", "Выполнена"]]  # выполнен без номера — короткая строка
        sheet = WaybillSheet(SHEET_URL)
        with mock.patch.object(
            sheet, "load_rows", return_value=(header, rows)
        ):
            self.assertEqual(sheet.find_entries(TOMORROW), [])

    def test_schedule_without_results_block(self) -> None:
        sheet = WaybillSheet(SHEET_URL)
        header = ["Дата рейса", "Данные бланка"]
        rows = [[TOMORROW_STR, json.dumps(["A", "", "", "", "", "9:00", 0])]]
        with mock.patch.object(
            sheet, "load_rows", return_value=(header, rows)
        ):
            entries = sheet.find_entries(TOMORROW)
        self.assertEqual([x.order for x in entries], ["A"])

    def test_find_entries_skips_completed(self) -> None:
        rows = [
            WAYBILL_ROW,  # итог «Выполнена» — не попадает в отчёт
            [*WAYBILL_ROW[:8], "", *WAYBILL_ROW[9:]],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.csv"
            write_waybill_csv(path, rows)
            entries = WaybillSheet.from_csv_file(str(path)).find_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].order, WAYBILL_ROW[0])

    def test_order_signature(self) -> None:
        self.assertEqual(
            WaybillSheet._order_signature("№ MV3_26_4\nПЗ 447"),
            WaybillSheet._order_signature("№ MV3_26_4 / ПЗ 447"),
        )
        self.assertEqual(WaybillSheet._order_signature(""), "|")

    def test_no_waybill_section(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, _ = self.run_main(tmp, {})
        self.assertEqual(self.exit_code, 1)
        self.assertIn("не задана секция путевого листа", out)

    def test_table_load_error(self) -> None:
        sheet = self.make_sheet([])
        sheet.find_entries.side_effect = ValueError("битая таблица")
        with tempfile.TemporaryDirectory() as tmp:
            out, _ = self.run_main(tmp, self.config(), sheet=sheet)
        self.assertEqual(self.exit_code, 1)
        self.assertIn("Не удалось загрузить таблицу", out)

    def test_preview(self) -> None:
        sheet = self.make_sheet([make_entry()])
        with tempfile.TemporaryDirectory() as tmp:
            args = ["waybill", "--config", str(Path(tmp) / "config.json")]
            out, bot = self.run_main(
                tmp, self.config(), sheet=sheet, argv=[*args, "--dry-run"]
            )
            self.assertFalse((Path(tmp) / "sent.json").exists())
        sheet.find_entries.assert_called_once_with(TOMORROW)
        bot.assert_not_called()
        self.assertIn(TOMORROW_STR, out)

    def test_no_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, _ = self.run_main(
                tmp,
                self.config(),
                sheet=self.make_sheet([make_entry()]),
                no_bot=True,
            )
        self.assertIn("Токен бота не задан", out)

    def test_send_new_and_skip_duplicates(self) -> None:
        sheet = self.make_sheet([make_entry()])
        with tempfile.TemporaryDirectory() as tmp:
            out1, bot_cls = self.run_main(
                tmp, self.config(), sheet=sheet, env_token="t"
            )
            out2, _ = self.run_main(
                tmp, self.config(), sheet=sheet, env_token="t"
            )
        self.assertIn("отправлено 1 строк", out1)
        self.assertIn("новых строк нет", out2)
        send = bot_cls.return_value.send_message
        send.assert_called_once()
        payload = send.call_args[0][1]
        self.assertIn("🚚 Путевой лист", payload)
        self.assertIn("№ 1 · ПЗ 1", payload)

    def test_force_resends_all_entries(self) -> None:
        sheet = self.make_sheet([make_entry()])
        args = ["waybill", "--config"]
        with tempfile.TemporaryDirectory() as tmp:
            config_path = str(Path(tmp) / "config.json")
            out1, bot1 = self.run_main(
                tmp,
                self.config(),
                sheet=sheet,
                env_token="t",
                argv=[*args, config_path],
            )
            out2, bot2 = self.run_main(
                tmp,
                self.config(),
                sheet=sheet,
                env_token="t",
                argv=[*args, config_path, "--force"],
            )
            out3, _ = self.run_main(
                tmp, self.config(), sheet=sheet, env_token="t",
                argv=[*args, config_path],
            )
        bot1.return_value.send_message.assert_called_once()
        bot2.return_value.send_message.assert_called_once()
        self.assertIn("отправлено 1 строк", out1)
        self.assertIn("отправлено 1 строк", out2)
        self.assertIn("новых строк нет", out3)

    def test_send_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, _ = self.run_main(
                tmp,
                self.config(),
                sheet=self.make_sheet([make_entry()]),
                env_token="t",
                send_side_effect=MaxApiError(500, "down"),
            )
        self.assertIn("Не удалось отправить", out)

    def test_sheet_without_csv_url_skipped(self) -> None:
        sheet = self.make_sheet([make_entry()])
        sheet.csv_url = None
        with tempfile.TemporaryDirectory() as tmp:
            _out, bot_cls = self.run_main(
                tmp, self.config(), sheet=sheet, env_token="t"
            )
            bot_cls.return_value.send_message.assert_not_called()


if __name__ == "__main__":
    unittest.main()
