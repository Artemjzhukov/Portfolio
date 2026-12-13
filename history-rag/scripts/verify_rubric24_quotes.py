"""Сверка цитат рубрики 24 с текстовым слоем ДЕМО 2024 (PDF с. 15–16).

Нормализатор и индекс страниц берутся из ``scripts/verify_kb_quotes.py``, чтобы
правило сравнения было ровно тем же, что и у сверки документа таксономии.

Запуск из корня репозитория (нужен локальный `corpus_raw/`, в git его нет)::

    python scripts/verify_rubric24_quotes.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from scripts.verify_kb_quotes import PageIndex, normalize  # noqa: E402

CORPUS = PROJECT / "corpus_raw/kb_sources/social_studies"
RUBRIC = PROJECT / "data/criteria/social_studies/task_24_2024.json"
MANIFEST = PROJECT / "scripts/rubric24_quotes.json"
REPORT = PROJECT / "scripts/verify_rubric24.txt"


def main() -> int:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    rubric_text = normalize(RUBRIC.read_text(encoding="utf-8"))
    index = PageIndex.from_corpus(CORPUS, years=[2024])

    lines = ["цитата | страница в citation | найдено на | вердикт"]
    counts = {"ok": 0, "page_mismatch": 0, "not_found": 0, "not_in_file": 0}
    for entry in manifest:
        label, quote, page = entry["label"], entry["quote"], entry["page"]
        pages = sorted(
            {p for loc in index.locate(quote) if loc.year == 2024 and loc.kind == "demo"
             for p in loc.pages}
        )
        if not pages:
            verdict = "not_found"
        elif page in pages:
            verdict = "ok"
        else:
            verdict = "page_mismatch"
        counts[verdict] += 1
        if normalize(quote) not in rubric_text:
            counts["not_in_file"] += 1
            verdict += " + дословно отсутствует в файле рубрики"
        lines.append(f"{label} | с. {page} | {pages or '-'} | {verdict}")

    summary = (
        f"quotes: {len(manifest)}, ok: {counts['ok']}, "
        f"page mismatch: {counts['page_mismatch']}, not found: {counts['not_found']}, "
        f"not in rubric file: {counts['not_in_file']}"
    )
    lines.append("")
    lines.append(summary)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if counts["ok"] == len(manifest) and counts["not_in_file"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
