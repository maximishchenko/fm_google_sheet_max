"""Обёртка над argparse с аргументами приложения."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

DEFAULT_CONFIG_PATH = Path.cwd() / "config.json"


class ArgsParser:
    """Парсит аргументы командной строки приложения."""

    def __init__(self) -> None:
        """Создаёт парсер с аргументами приложения."""
        self._parser = argparse.ArgumentParser(
            prog="google_sheet_max",
            description=(
                "Отправляет менеджерам их задачи на сегодня "
                "из Google-таблиц в MAX."
            ),
        )
        self._parser.add_argument(
            "csv",
            type=Path,
            nargs="?",
            default=None,
            help="локальный CSV-файл для вывода задач без отправки",
        )
        self._parser.add_argument(
            "--config",
            type=Path,
            default=DEFAULT_CONFIG_PATH,
            help=(
                "путь к файлу конфигурации "
                f"(по умолчанию: {DEFAULT_CONFIG_PATH})"
            ),
        )
        self._parser.add_argument(
            "--type",
            choices=("current", "expired"),
            default="current",
            help=(
                "тип обработки: current — задачи на сегодня, "
                "expired — просроченные задачи (по умолчанию: current)"
            ),
        )

    def parse_args(
        self, args: Sequence[str] | None = None
    ) -> argparse.Namespace:
        """Возвращает разобранные аргументы командной строки."""
        return self._parser.parse_args(args)
