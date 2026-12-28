"""Отправляет менеджерам их задачи на сегодня из Google-таблиц в MAX.

Задачей на сегодня считается строка, у которой дедлайн приходится на
сегодняшнее число (состояние «Сегодня»).

Настройки задаются в файле config.json в текущем рабочем каталоге:

{
    "max_bot_token": "токен бота MAX",
    "tables": [
        {
            "url": "https://docs.google.com/spreadsheets/d/<id>/edit?gid=<gid>",
            "chat_ids": ["213842560", "987654321"]
        }
    ]
}

Токен можно также задать переменной окружения MAX_BOT_TOKEN
(переменная имеет приоритет над config.json).

Если таблицы закрыты для публичного доступа, задайте в config.json ключ
"service_account_file" — путь к JSON-ключу сервисного аккаунта Google
(см. README). Тогда данные читаются через Sheets API с авторизацией.

Скрипт рассчитан на запуск по расписанию: уже отправленные задачи
запоминаются в файле sent_tasks.json, повторно не отправляются.
Если новых задач на сегодня нет — сообщение не отправляется.
Список отправленных сбрасывается каждый день.

Запуск из корня проекта:
    python -m google_sheet_max            — обработать таблицы из config.json
    python -m google_sheet_max sheet.csv — вывести задачи из локального CSV
    python -m google_sheet_max --config other.json — другой файл конфигурации
    python -m google_sheet_max --type expired — просроченные задачи
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
from datetime import date
from pathlib import Path
from typing import Any, cast

from google_sheet_max.cli import ArgsParser
from google_sheet_max.max_bot import MaxApiError, MaxBot
from google_sheet_max.state_store import SentTasksStore
from google_sheet_max.tasks_report import Task, TaskSheet, TasksReport

if sys.platform == "win32":
    cast("Any", sys.stdout).reconfigure(encoding="utf-8")

STATE_PATH = Path.cwd() / "sent_tasks.json"

# ошибки, при которых таблицу или отправку просто пропускаем
RECOVERABLE_ERRORS = (OSError, ValueError, urllib.error.URLError, MaxApiError)


def load_config(config_path: Path) -> dict[str, Any]:
    """Читает config.json; завершает программу, если файла нет."""
    try:
        text = config_path.read_text(encoding="utf-8")
        config: dict[str, Any] = json.loads(text)
    except FileNotFoundError:
        print(f"Не найден файл конфигурации: {config_path}")
        sys.exit(1)
    return config


def create_bot(config: dict[str, Any]) -> MaxBot | None:
    """Создаёт бота MAX по токену из окружения или конфига."""
    token = os.environ.get("MAX_BOT_TOKEN") or config.get("max_bot_token")
    if not token:
        return None
    return MaxBot(str(token))


def find_tasks(
    sheet: TaskSheet, today: date, processing_type: str
) -> list[Task]:
    """Возвращает задачи листа в зависимости от типа обработки."""
    if processing_type == "expired":
        return sheet.find_expired_tasks(today)
    return sheet.find_today_tasks(today)


def main() -> None:
    """Точка входа."""
    today = date.today()
    args = ArgsParser().parse_args()
    processing_type: str = args.type
    title = (
        "🔴 Просроченные задачи" if processing_type == "expired"
        else "🟢 Новые задачи"
    )

    if args.csv is not None:
        sheet = TaskSheet.from_csv_file(str(args.csv))
        print(TasksReport(today, find_tasks(sheet, today, processing_type)))
        return

    config = load_config(args.config)
    bot = create_bot(config)
    service_account = config.get("service_account_file")
    tables = config.get("tables", [])
    if not tables:
        print("В config.json не задан список таблиц (tables).")
        sys.exit(1)

    state = SentTasksStore(STATE_PATH, today)

    for table in tables:
        url = str(table.get("url", ""))
        chat_ids = [str(chat_id) for chat_id in table.get("chat_ids", [])]
        print(f"\nТаблица: {url}")
        try:
            sheet = TaskSheet(url, service_account=service_account)
            tasks = find_tasks(sheet, today, processing_type)
        except RECOVERABLE_ERRORS as exc:
            print(f"  Не удалось загрузить таблицу: {exc}")
            continue
        print(TasksReport(today, tasks))
        if bot is None:
            print("  Токен бота не задан — сообщения не отправлены.")
            continue
        if sheet.csv_url is None:
            continue

        sheet_key = f"{sheet.csv_url}|{processing_type}"
        for chat_id in chat_ids:
            new_tasks = state.filter_new(sheet_key, chat_id, tasks)
            if not new_tasks:
                print(f"  Чат {chat_id}: новых задач нет, не отправляю.")
                continue
            report = TasksReport(today, new_tasks, title=title).build()
            try:
                bot.send_message(chat_id, report)
            except RECOVERABLE_ERRORS as exc:
                print(f"  Не удалось отправить в чат {chat_id}: {exc}")
                continue
            state.mark_sent(sheet_key, chat_id, new_tasks)
            # сохраняем сразу, чтобы при падении или параллельном запуске
            # по расписанию рассылка не дублировалась
            state.save()
            print(f"  Чат {chat_id}: отправлено {len(new_tasks)} новых задач.")

    state.save()


if __name__ == "__main__":
    main()
