#!/usr/bin/env python
"""Применение JSON-блока из документа KB к реестру ``data/kb/*_format_changes.json``.

Один источник правды для записей — markdown-документ с ```json-блоком
(например ``docs/kb_history_format_changes.md``). Скрипт читает блок,
валидирует его схемой ``app.kb_schemas.FormatChangeRegistry`` и пишет файл
реестра ровно этим содержимым (``indent=2``, ``ensure_ascii=False``,
завершающий перевод строки + sha256 в выводе).

Свойства:
- ничего не пишет без ``--write`` (по умолчанию — сверка и печать хеша);
- ``--check`` падает с кодом 1, если файл и документ расходятся (для CI);
- не трогает ``app/`` и не меняет ``status`` записей: повышение
  ``internal → official`` — отдельный акт приёмки, а не побочный эффект.

Примеры::

    python scripts/apply_kb_format_changes.py --check
    python scripts/apply_kb_format_changes.py --write
    python scripts/apply_kb_format_changes.py --doc docs/kb_history_format_changes.md --write
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.kb_schemas import FormatChangeRegistry  # noqa: E402

JSON_BLOCK_RE = re.compile(r"```json\s*\n(.*?)```", re.S)

DEFAULT_DOC = Path("docs/kb_history_format_changes.md")
DEFAULT_KB = Path("data/kb/history_format_changes.json")


def load_doc_block(doc_path: Path) -> dict:
    """Первый ```json-блок документа как dict."""
    text = doc_path.read_text(encoding="utf-8")
    blocks = JSON_BLOCK_RE.findall(text)
    if not blocks:
        raise SystemExit(f"{doc_path}: не найден ```json-блок с записями")
    return json.loads(blocks[0])


def dump_registry(payload: dict) -> str:
    """Канонический вид файла реестра (LF; перевод в os.linesep — при записи)."""
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def normalize(text: str) -> str:
    """Сравнение не должно зависеть от CRLF/LF: остальные `data/kb/*.json` — CRLF."""
    return text.replace("\r\n", "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--doc", type=Path, default=ROOT / DEFAULT_DOC)
    parser.add_argument("--kb", type=Path, default=ROOT / DEFAULT_KB)
    parser.add_argument(
        "--write",
        action="store_true",
        help="записать файл реестра (иначе только сверить и напечатать хеш)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="выйти с кодом 1, если файл реестра расходится с документом",
    )
    args = parser.parse_args(argv)

    payload = load_doc_block(args.doc)
    registry = FormatChangeRegistry.model_validate(payload)
    expected = dump_registry(payload)

    if args.write:
        # newline="" + явная подстановка os.linesep: файл остаётся в тех же
        # окончаниях строк, что и остальные data/kb/*.json (CRLF на Windows).
        args.kb.write_text(expected.replace("\n", os.linesep), encoding="utf-8", newline="")

    raw = args.kb.read_bytes() if args.kb.is_file() else b""
    digest = hashlib.sha256(raw).hexdigest()
    same = normalize(raw.decode("utf-8")) == expected

    print(f"документ: {args.doc}")
    print(f"реестр:   {args.kb}")
    print(f"записей в документе: {len(registry.changes)}")
    print(f"переходов: {len({(c.year_from, c.year_to) for c in registry.changes})}")
    print(f"aspect'ов: {len({c.aspect for c in registry.changes})}")
    print(f"статусы:   {sorted({c.status for c in registry.changes})}")
    print(f"байт:      {len(raw)}")
    print(f"sha256:    {digest}")

    if same:
        print("файл реестра совпадает с документом один-в-один")
        return 0
    print("расхождение: файл реестра не совпадает с документом")
    return 1 if args.check else 0


if __name__ == "__main__":
    raise SystemExit(main())
