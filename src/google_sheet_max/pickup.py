"""Рассылка заявок на забор товара и материалов в MAX."""

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from google_sheet_max.main import create_bot, load_config
from google_sheet_max.state_store import SentTasksStore
from google_sheet_max.tasks_report import parse_date
from google_sheet_max.waybill import (
    RECOVERABLE_ERRORS,
    TripSheet,
    parse_args,
    resolve_trip_date,
)

STATE_PATH = Path.cwd() / "sent_pickup.json"
COLUMNS = (
    "Дата рейса",
    "Время заезда",
    "Порядок заезда",
    "Поставщик",
    "Город и адрес забора",
    "Телефон",
    "Что забрать",
    "Количество",
    "№ заявки / заказа",
    "Кто планирует",
    "Состояние",
    "Итог забора",
    "Комментарий / остаток",
    "Фактическая дата забора",
    "ID забора",
)


@dataclass
class Pickup:
    """Заявка на забор у поставщика."""

    key: str
    position: int
    time: str
    text: str


def read_pickups(source: str, target: date) -> list[Pickup]:
    """Выбирает незакрытые заявки из первой части листа."""
    rows = csv.reader(io.StringIO(source))
    for row in rows:
        if tuple(x.strip() for x in row[: len(COLUMNS)]) == COLUMNS:
            break
    else:
        raise ValueError("Не найдены заголовки листа забора товара")

    pickups: dict[str, Pickup] = {}
    for row in rows:
        cells = [x.strip() for x in row[:15]] + [""] * (15 - len(row))
        if parse_date(cells[0]) != target or cells[11] or cells[13]:
            continue
        if not (cells[3] or cells[6]):
            continue
        # В новых заявках ID может ещё отсутствовать.
        key = (
            cells[14]
            or hashlib.sha256(json.dumps(cells[1:10]).encode()).hexdigest()
        )
        lines = [
            f"{COLUMNS[i]}: {cells[i]}"
            for i in (1, 3, 4, 5, 6, 7, 8, 9, 10, 12)
            if cells[i]
        ]
        pickups[key] = Pickup(
            key,
            int(cells[2]) if cells[2].isdecimal() else 10**9,
            cells[1].zfill(5) if cells[1] else "24:00",
            "\n".join(lines),
        )
    return sorted(pickups.values(), key=lambda p: (p.position, p.time))


def report(target: date, entries: list[Pickup]) -> str:
    """Формирует список заявок на рейс."""
    title = f"📦 Забор товара и материалов на {target:%d.%m.%Y}"
    return "\n\n".join(
        [title, *(f"{i}. {p.text}" for i, p in enumerate(entries, 1))]
    )


def main() -> None:
    """Показывает заявки или отправляет новые в настроенные чаты."""
    args = parse_args(prog="google_sheet_max.pickup")
    try:
        target = resolve_trip_date(args.date)
        if args.csv:
            source = args.csv.read_text(encoding="utf-8-sig")
        else:
            config = load_config(args.config)
            settings = config.get("pickup", {})
            sheet = TripSheet(
                settings.get("url", ""),
                service_account=config.get("service_account_file"),
            )
            source = sheet.read_csv_text()
        entries = read_pickups(source, target)
    except RECOVERABLE_ERRORS as exc:
        raise SystemExit(f"Ошибка загрузки заявок pickup: {exc}") from exc
    if not entries:
        print(f"На {target:%d.%m.%Y} нет заявок на забор.")
        return
    if args.csv or args.dry_run:
        print(report(target, entries))
        return
    bot = create_bot(config)
    chats = settings.get("chat_ids")
    if not bot or not isinstance(chats, list) or not chats:
        raise SystemExit("Проверьте токен MAX и pickup.chat_ids")
    state = SentTasksStore(STATE_PATH)
    key = f"{sheet.csv_url}|{target.isoformat()}"
    failed = False
    for chat in map(str, chats):
        new = entries if args.force else state.filter_new(key, chat, entries)
        if not new:
            print(f"Чат {chat}: новых заявок нет.")
            continue
        try:
            bot.send_message(chat, report(target, new))
        except RECOVERABLE_ERRORS as exc:
            print(f"Ошибка отправки в чат {chat}: {exc}")
            failed = True
            continue
        if not args.force:
            state.mark_sent(key, chat, new)
            state.save()
        print(f"Чат {chat}: отправлено заявок — {len(new)}.")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
