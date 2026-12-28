"""Рассылка задач на выезд из листа «Задачи» в MAX.

Лист «Задачи · <исполнитель>» ведёт выезды по клиентам: дата выезда,
вид работы, изделие, статус. Задачей на дату считается строка, у
которой «Дата выезда» приходится на выбранную дату, а «Статус» —
«Запланировано».
"""

from __future__ import annotations

import csv
import io
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

from google_sheet_max.main import create_bot, load_config
from google_sheet_max.state_store import SentTasksStore
from google_sheet_max.tasks_report import parse_date
from google_sheet_max.waybill import RECOVERABLE_ERRORS, TripSheet, parse_args

if sys.platform == "win32":
    cast("Any", sys.stdout).reconfigure(encoding="utf-8")

STATE_PATH = Path.cwd() / "sent_visits.json"

_STATUS = "Запланировано"
_TITLE_PREFIX = "FOURA HOME · "


@dataclass
class VisitTask:
    """Одна задача на выезд — строка листа «Задачи»."""

    order: str
    client: str
    phone: str
    address: str
    work: str
    description: str
    product: str
    warranty: str
    comment: str

    @property
    def key(self) -> str:
        """Уникальный ключ строки для дедупликации отправленных."""
        return f"{self.order}|{self.client}|{self.address}"


def read_tasks(source: str, target: date) -> tuple[str, list[VisitTask]]:
    """Читает лист «Задачи» и возвращает заголовок и задачи на дату."""
    rows = list(csv.reader(io.StringIO(source)))
    if not rows:
        raise ValueError("пустой лист «Задачи»")
    title = rows[0][0].strip()
    if title.startswith(_TITLE_PREFIX):
        title = title[len(_TITLE_PREFIX) :].strip()
    header: list[str] | None = None
    data: list[list[str]] = []
    for i, row in enumerate(rows):
        if any(cell.strip() == "№ заказа / ПЗ" for cell in row):
            header = row
            data = rows[i + 1 :]
            break
    if header is None:
        raise ValueError("не найдена строка заголовков («№ заказа / ПЗ»)")
    col = {name.strip(): i for i, name in enumerate(header)}

    def cell(row: list[str], name: str) -> str:
        idx = col.get(name)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    tasks = []
    for row in data:
        if parse_date(cell(row, "Дата выезда")) != target:
            continue
        if cell(row, "Статус") != _STATUS:
            continue
        order = cell(row, "№ заказа / ПЗ")
        if not order:
            raise ValueError("в задаче не заполнен «№ заказа / ПЗ»")
        tasks.append(
            VisitTask(
                order=order,
                client=cell(row, "Клиент"),
                phone=cell(row, "Телефон"),
                address=cell(row, "Адрес"),
                work=cell(row, "Вид работы"),
                description=cell(row, "Описание работы"),
                product=cell(row, "Изделие"),
                warranty=cell(row, "Гарантия"),
                comment=cell(row, "Примечание"),
            ),
        )
    return title, tasks


def report(title: str, target: date, tasks: list[VisitTask]) -> str:
    """Формирует список задач на выезд."""
    lines = [f"{title} на {target:%d.%m.%Y}", "=" * 50]
    if not tasks:
        lines.append("На эту дату задач не запланировано.")
        return "\n".join(lines)
    lines.append(f"Всего задач: {len(tasks)}")
    for number, task in enumerate(tasks, start=1):
        lines.append("")
        order = task.order.replace("\n", " · ")
        lines.append(f"{number}. [{order}] {task.work}")
        lines.append(f"   Клиент: {task.client}")
        if task.phone:
            lines.append(f"   Телефон: {task.phone}")
        if task.address:
            lines.append(f"   Адрес: {task.address}")
        if task.product:
            product = task.product.replace("\n", "; ")
            lines.append(f"   Изделие: {product}")
        if task.description:
            lines.append(f"   Описание: {task.description}")
        if task.warranty and task.warranty != "Нет":
            lines.append(f"   Гарантия: {task.warranty}")
        if task.comment:
            lines.append(f"   Примечание: {task.comment}")
    return "\n".join(lines)


def resolve_visit_date(value: str | None) -> date:
    """Возвращает дату выезда: из аргумента или сегодняшнее число."""
    if value is None:
        return date.today()
    trip_date = parse_date(value)
    if trip_date is None:
        msg = f"не удалось разобрать дату выезда: {value}"
        raise ValueError(msg)
    return trip_date


def main() -> None:
    """Показывает задачи или отправляет новые в настроенные чаты."""
    args = parse_args(prog="google_sheet_max.visits", default_date="сегодня")
    trip_date = resolve_visit_date(args.date)

    if args.csv is not None:
        source = args.csv.read_text(encoding="utf-8-sig")
        try:
            title, tasks = read_tasks(source, trip_date)
        except ValueError as exc:
            print(f"Не удалось прочитать лист: {exc}")
            sys.exit(1)
        print(report(title, trip_date, tasks))
        return

    config = load_config(args.config)
    settings = config.get("visits")
    if not settings:
        print("В config.json не задана секция задач на выезд (visits).")
        sys.exit(1)
    chat_ids = [str(chat_id) for chat_id in settings.get("chat_ids", [])]
    try:
        sheet = TripSheet(
            str(settings.get("url", "")),
            service_account=config.get("service_account_file"),
        )
        title, tasks = read_tasks(sheet.read_csv_text(), trip_date)
    except RECOVERABLE_ERRORS as exc:
        print(f"Не удалось загрузить таблицу: {exc}")
        sys.exit(1)
    print(report(title, trip_date, tasks))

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
            new_tasks = tasks
        else:
            new_tasks = state.filter_new(sheet_key, chat_id, tasks)
        if not new_tasks:
            print(f"Чат {chat_id}: новых задач нет, не отправляю.")
            continue
        text = report(title, trip_date, new_tasks)
        try:
            bot.send_message(chat_id, text)
        except RECOVERABLE_ERRORS as exc:
            print(f"Не удалось отправить в чат {chat_id}: {exc}")
            continue
        if not args.force:
            state.mark_sent(sheet_key, chat_id, new_tasks)
            # сохраняем сразу, чтобы при падении или параллельном запуске
            # по расписанию рассылка не дублировалась
            state.save()
        print(f"Чат {chat_id}: отправлено {len(new_tasks)} задач.")

    state.save()


if __name__ == "__main__":
    main()
