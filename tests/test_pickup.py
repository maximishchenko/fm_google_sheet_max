"""Проверки рассылки заявок без сетевых обращений."""

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from google_sheet_max import pickup
from google_sheet_max.waybill import TripSheet

HEADER = (
    "Дата рейса,Время заезда,Порядок заезда,Поставщик,Город и адрес забора,"
    "Телефон,Что забрать,Количество,№ заявки / заказа,Кто планирует,Состояние,"
    "Итог забора,Комментарий / остаток,"
    "Фактическая дата забора,ID забора,Ключ рейса,Поставщик / контакт,Телефон"
)
CSV = f"""Забор
{HEADER}
16.12.2026,,,Склад,Город,123,"Ткань,
нитки",2
16.12.2026,9:00,1,База,,,Клей,,,,Запланировано,,Звонить,,id
16.12.2026,,,База,,,Стекло
16.12.2026,,,База,,,Отмена,,,,,Отменено
16.12.2026,,,База,,,Готово,,,,,,,16.12.2026
16.12.2026
17.12.2026,,,База,,,Завтра
"""
ARGS = ["pickup", "--date", "16.12.2026"]
CONFIG = {
    "pickup": {
        "url": "https://docs.google.com/spreadsheets/d/abc/edit?gid=7310701",
        "chat_ids": [1, 2],
    }
}


class TestPickup(unittest.TestCase):
    def test_select(self) -> None:
        entries = pickup.read_pickups(CSV, date(2026, 12, 16))
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0].key, "id")
        self.assertIn("Звонить", entries[0].text)
        self.assertIn("Ткань,\nнитки", entries[1].text)
        self.assertIn("Стекло", entries[2].text)
        with self.assertRaises(ValueError):
            pickup.read_pickups("html", date.today())

    def test_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.csv"
            path.write_text(CSV, encoding="utf-8-sig")
            with (
                patch.object(sys, "argv", [*ARGS, str(path)]),
                patch.object(pickup, "create_bot") as bot,
            ):
                pickup.main()
                bot.assert_not_called()

    def test_send(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(pickup, "STATE_PATH", Path(tmp) / "state.json"),
            patch.object(pickup, "load_config", return_value=CONFIG),
            patch.object(
                TripSheet, "read_csv_text", return_value=CSV
            ) as read,
            patch.object(pickup, "create_bot") as bot,
            patch.object(sys, "argv", [*ARGS, "--dry-run"]),
        ):
            pickup.main()
            bot.assert_not_called()
            self.assertFalse(pickup.STATE_PATH.exists())
            sys.argv.pop()
            send = bot.return_value.send_message
            send.side_effect = [OSError(), None, None]
            with self.assertRaises(SystemExit):
                pickup.main()
            pickup.main()
            self.assertEqual(
                [x.args[0] for x in send.call_args_list], ["1", "2", "1"]
            )
            self.assertNotIn("Отмена", send.call_args.args[1])
            bot.return_value = None
            with self.assertRaises(SystemExit):
                pickup.main()
            read.return_value = HEADER
            pickup.main()
            read.return_value = ""
            with self.assertRaises(SystemExit):
                pickup.main()
