"""Тесты модуля рассылки задач на выезд google_sheet_max.visits."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock

from google_sheet_max import visits
from google_sheet_max.max_bot import MaxApiError
from google_sheet_max.visits import (
    VisitTask,
    read_tasks,
    report,
    resolve_visit_date,
)

TODAY = date.today()
TODAY_STR = TODAY.strftime("%d.%m.%Y")

TASK_KWARGS = {
    "order": "№ MV1_26_121 / ПЗ 470",
    "client": "Онуфриенко Сергей Александрович",
    "phone": "8-938-332-45-90",
    "address": "г. МВ, ул. Советская, д. 72",
    "work": "Подсветка",
    "description": "заменить блок питания",
    "product": "Кухня МДФ в пленке",
    "warranty": "Нет",
    "comment": "позвонить заранее",
}

VISITS_CSV = "\n".join(
    [
        "FOURA HOME · Задачи · Анесян Ваник,,,,,,,,,,",
        (
            "Гарантия,Дата выезда,Клиент,Телефон,Адрес,Вид работы,"
            "Описание работы,Изделие,№ заказа / ПЗ,Статус,Примечание"
        ),
        (
            "Нет,{date1} 00:00,Онуфриенко Сергей Александрович,"
            "8-938-332-45-90,г. МВ Советская 72,Подсветка,,"
            "Кухня МДФ в пленке,№ MV1_26_121 / ПЗ 470,Запланировано,"
            "позвонить заранее"
        ),
        (
            "Да,{date1},Гарантийный клиент,8-900,адрес,"
            "Подключение,шумит мотор,Ресепшн,№ 61 / ПЗ 61,"
            "Запланировано,"
        ),
        (
            "Нет,{date1},Выполненный клиент,8-901,адрес,"
            "Подсветка,,Кухня,№ 62 / ПЗ 62,Выполнено,"
        ),
        (
            "Нет,{date2},Чужая дата,8-902,адрес,"
            "Подсветка,,Кухня,№ 63 / ПЗ 63,Запланировано,"
        ),
    ]
).format(date1=TODAY_STR, date2="01.01.2026")


def make_task(**overrides: Any) -> VisitTask:
    """Создаёт тестовую задачу с переопределяемыми полями."""
    fields = dict(TASK_KWARGS)
    fields.update(overrides)
    return VisitTask(**fields)


class TestVisitTask(unittest.TestCase):
    """Тесты модели задачи на выезд."""

    def test_key(self) -> None:
        task = make_task()
        self.assertEqual(
            task.key,
            "№ MV1_26_121 / ПЗ 470|Онуфриенко Сергей Александрович"
            "|г. МВ, ул. Советская, д. 72",
        )


class TestReadTasks(unittest.TestCase):
    """Тесты чтения листа «Задачи»."""

    def test_read_tasks(self) -> None:
        title, tasks = read_tasks(VISITS_CSV, TODAY)
        self.assertEqual(title, "Задачи · Анесян Ваник")
        self.assertEqual(len(tasks), 2)
        self.assertEqual(tasks[0].order, "№ MV1_26_121 / ПЗ 470")
        self.assertEqual(tasks[0].work, "Подсветка")
        self.assertEqual(tasks[0].comment, "позвонить заранее")
        self.assertEqual(tasks[1].warranty, "Да")

    def test_read_tasks_empty_day(self) -> None:
        _title, tasks = read_tasks(VISITS_CSV, date(2001, 1, 1))
        self.assertEqual(tasks, [])

    def test_empty_source(self) -> None:
        with self.assertRaises(ValueError):
            read_tasks("", TODAY)

    def test_header_not_found(self) -> None:
        with self.assertRaises(ValueError):
            read_tasks("только заголовок\n", TODAY)

    def test_short_row(self) -> None:
        short = (
            f"Нет,{TODAY_STR},Короткий клиент,8-903,,Подсветка,,,"
            "№ 64 / ПЗ 64,Запланировано"
        )
        title, tasks = read_tasks(VISITS_CSV + "\n" + short, TODAY)
        self.assertEqual(title, "Задачи · Анесян Ваник")
        self.assertEqual(len(tasks), 3)
        self.assertEqual(tasks[2].comment, "")
        self.assertEqual(tasks[2].product, "")

    def test_order_missing(self) -> None:
        bad = VISITS_CSV.replace("№ MV1_26_121 / ПЗ 470", "")
        with self.assertRaises(ValueError):
            read_tasks(bad, TODAY)


class TestReport(unittest.TestCase):
    """Тесты построения отчёта по задачам на выезд."""

    def test_empty(self) -> None:
        text = report("Задачи · Анесян Ваник", TODAY, [])
        self.assertIn("Задачи · Анесян Ваник на " + TODAY_STR, text)
        self.assertIn("На эту дату задач не запланировано.", text)

    def test_with_tasks(self) -> None:
        tasks = [
            make_task(),
            make_task(
                order="№ 2",
                phone="",
                address="",
                work="Подключение",
                description="",
                product="",
                warranty="Да",
                comment="",
            ),
        ]
        text = report("Задачи · Анесян Ваник", TODAY, tasks)
        self.assertIn("Всего задач: 2", text)
        self.assertIn("1. [№ MV1_26_121 / ПЗ 470] Подсветка", text)
        self.assertIn("Клиент: Онуфриенко Сергей Александрович", text)
        self.assertIn("Телефон: 8-938-332-45-90", text)
        self.assertIn("Адрес: г. МВ, ул. Советская, д. 72", text)
        self.assertIn("Изделие: Кухня МДФ в пленке", text)
        self.assertIn("Описание: заменить блок питания", text)
        self.assertIn("Примечание: позвонить заранее", text)
        # гарантия «Нет», пустые поля и гарантийное «Да»
        self.assertNotIn("Гарантия: Нет", text)
        self.assertNotIn("Телефон:", text.split("2. [")[1].splitlines()[2])
        self.assertIn("Гарантия: Да", text)


class TestResolveVisitDate(unittest.TestCase):
    """Тесты выбора даты выезда."""

    def test_default_today(self) -> None:
        self.assertEqual(resolve_visit_date(None), date.today())

    def test_from_string(self) -> None:
        self.assertEqual(resolve_visit_date("10.12.2026"), date(2026, 12, 10))

    def test_invalid(self) -> None:
        with self.assertRaises(ValueError):
            resolve_visit_date("сегодня")


class TestVisitsMain(unittest.TestCase):
    """Тесты оркестрации в модуле visits."""

    def run_main(
        self,
        tmp: str,
        config: dict[str, Any],
        csv_text: str | None = None,
        env_token: str | None = None,
        argv: list[str] | None = None,
        send_side_effect: object = None,
        no_bot: bool = False,
        csv_url: object = "sheet-url",
    ) -> tuple[str, mock.Mock, mock.Mock]:
        """Запускает visits.main() с конфигом во временном каталоге."""
        config_path = Path(tmp) / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        state_path = Path(tmp) / "sent.json"
        env = {"MAX_BOT_TOKEN": env_token} if env_token else {}
        out = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(visits, "STATE_PATH", state_path)
            )
            stack.enter_context(
                mock.patch.object(
                    sys,
                    "argv",
                    argv or ["visits", "--config", str(config_path)],
                )
            )
            stack.enter_context(mock.patch.dict("os.environ", env, clear=True))
            bot_cls = stack.enter_context(
                mock.patch.object(visits, "create_bot")
            )
            if no_bot:
                bot_cls.return_value = None
            if send_side_effect is not None:
                send_mock = bot_cls.return_value.send_message
                send_mock.side_effect = send_side_effect
            sheet_cls = stack.enter_context(
                mock.patch.object(visits, "TripSheet")
            )
            sheet_cls.return_value.csv_url = csv_url
            sheet_cls.return_value.read_csv_text.return_value = (
                csv_text if csv_text is not None else VISITS_CSV
            )
            self.exit_code = None
            try:
                with redirect_stdout(out):
                    visits.main()
            except SystemExit as exc:
                self.exit_code = exc.code
        return out.getvalue(), bot_cls, sheet_cls

    @staticmethod
    def config() -> dict[str, Any]:
        return {
            "visits": {
                "url": "https://docs.google.com/spreadsheets/d/x/edit?gid=1",
                "chat_ids": ["1"],
            },
        }

    def test_local_csv_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tasks.csv"
            path.write_text(VISITS_CSV, encoding="utf-8-sig")
            out = io.StringIO()
            with (
                mock.patch.object(
                    sys, "argv", ["visits", str(path), "--date", TODAY_STR]
                ),
                redirect_stdout(out),
            ):
                visits.main()
        self.assertIn("1. [№ MV1_26_121 / ПЗ 470] Подсветка", out.getvalue())

    def test_local_csv_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tasks.csv"
            path.write_text("пусто\n", encoding="utf-8")
            out = io.StringIO()
            self.exit_code = None
            try:
                with (
                    mock.patch.object(
                        sys,
                        "argv",
                        ["visits", str(path), "--date", TODAY_STR],
                    ),
                    redirect_stdout(out),
                ):
                    visits.main()
            except SystemExit as exc:
                self.exit_code = exc.code
        self.assertEqual(self.exit_code, 1)
        self.assertIn("Не удалось прочитать лист", out.getvalue())

    def test_no_visits_section(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, _bot, _sheet = self.run_main(tmp, {})
        self.assertEqual(self.exit_code, 1)
        self.assertIn("не задана секция задач на выезд", out)

    def test_table_load_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, _bot, _sheet = self.run_main(
                tmp,
                self.config(),
                csv_text="пусто\n",
            )
        self.assertEqual(self.exit_code, 1)
        self.assertIn("Не удалось загрузить таблицу", out)

    def test_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = ["visits", "--config", str(Path(tmp) / "config.json")]
            out, _bot, sheet_cls = self.run_main(
                tmp,
                self.config(),
                argv=[*args, "--dry-run"],
            )
            self.assertFalse((Path(tmp) / "sent.json").exists())
        sheet_cls.return_value.read_csv_text.assert_called_once()
        self.assertIn(TODAY_STR, out)

    def test_no_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, _bot, _sheet = self.run_main(tmp, self.config(), no_bot=True)
        self.assertIn("Токен бота не задан", out)

    def test_send_new_and_skip_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out1, bot_cls, _sheet = self.run_main(
                tmp, self.config(), env_token="t"
            )
            out2, _bot, _sheet = self.run_main(
                tmp, self.config(), env_token="t"
            )
        self.assertIn("отправлено 2 задач", out1)
        self.assertIn("новых задач нет", out2)
        send = bot_cls.return_value.send_message
        send.assert_called_once()
        payload = send.call_args[0][1]
        self.assertIn("Задачи · Анесян Ваник", payload)
        self.assertIn("№ MV1_26_121 / ПЗ 470", payload)

    def test_force_resends_all_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = ["visits", "--config"]
            config_path = str(Path(tmp) / "config.json")
            _out1, bot1, _s1 = self.run_main(
                tmp, self.config(), env_token="t", argv=[*args, config_path]
            )
            out2, bot2, _s2 = self.run_main(
                tmp,
                self.config(),
                env_token="t",
                argv=[*args, config_path, "--force"],
            )
        bot1.return_value.send_message.assert_called_once()
        bot2.return_value.send_message.assert_called_once()
        self.assertIn("отправлено 2 задач", out2)

    def test_send_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, _bot, _sheet = self.run_main(
                tmp,
                self.config(),
                env_token="t",
                send_side_effect=MaxApiError(500, "down"),
            )
        self.assertIn("Не удалось отправить", out)

    def test_sheet_without_csv_url_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _out, bot_cls, _sheet = self.run_main(
                tmp, self.config(), env_token="t", csv_url=None
            )
        bot_cls.return_value.send_message.assert_not_called()


if __name__ == "__main__":
    unittest.main()
