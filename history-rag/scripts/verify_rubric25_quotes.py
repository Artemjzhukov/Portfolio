"""Сверка цитат рубрики 25 с текстовым слоем ДЕМО 2024 (PDF с. 17).

Два независимых прохода, у каждого свой вердикт в отчёте:

1. **строгий** — общий ``normalize`` + ``PageIndex`` из ``scripts/verify_kb_quotes.py``
   (то же правило сравнения, что у сверки документов KB);
2. **со склейкой** — из страниц и из цитаты удалены **все** пробелы.

Второй проход нужен из-за вёрстки: в слое PDF 2024 ступень 25.1-1 записана
разрядкой «в н е с к о л ь к и х», поэтому читаемое «в нескольких» строго не
находится. Склейка применяется к обеим сторонам симметрично, а вердикт
печатается в отдельной колонке — «ok (разрядка)» нельзя спутать со строгим.

Запуск из корня репозитория (нужен локальный `corpus_raw/`, в git его нет)::

    python scripts/verify_rubric25_quotes.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from scripts.download_kb_sources import PdfDoc  # noqa: E402
from scripts.verify_kb_quotes import PageIndex, normalize  # noqa: E402

CORPUS = PROJECT / "corpus_raw/kb_sources/social_studies"
RUBRIC = PROJECT / "data/criteria/social_studies/task_25_2024.json"
MANIFEST = PROJECT / "scripts/rubric25_quotes.json"
REPORT = PROJECT / "scripts/verify_rubric25.txt"
YEAR = 2024


def squash(text: str) -> str:
    """Удалить все пробельные символы: разрядка букв перестаёт мешать поиску."""
    return re.sub(r"\s+", "", text)


def squash_index(corpus: Path, year: int) -> PageIndex:
    """Индекс страниц, в котором и текст, и запрос сравниваются без пробелов."""
    pages: dict[tuple[int, str], list[str]] = {}
    for pdf in sorted((corpus / str(year) / "pdf").glob("*.pdf")):
        if "ДЕМО" in pdf.name.upper():
            pages[(year, "demo")] = [squash(normalize(text)) for text in PdfDoc(pdf).pages]
    return PageIndex(pages)


def locate_pages(index: PageIndex, quote: str) -> list[int]:
    return sorted(
        {page for loc in index.locate(quote) if loc.year == YEAR and loc.kind == "demo"
         for page in loc.pages}
    )


def verdict(pages: list[int], expected: int) -> str:
    if not pages:
        return "not_found"
    return "ok" if expected in pages else "page_mismatch"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    rubric_text = RUBRIC.read_text(encoding="utf-8")
    strict_index = PageIndex.from_corpus(CORPUS, years=[YEAR])
    squeeze_index = squash_index(CORPUS, YEAR)
    rubric_strict, rubric_squeezed = normalize(rubric_text), squash(normalize(rubric_text))

    header = (
        "цитата | с. в citation | найдено строго | найдено со склейкой "
        "| есть в файле рубрики | вердикт"
    )
    lines = [header]
    counts = {"ok": 0, "ok (разрядка)": 0, "page_mismatch": 0, "not_found": 0, "not_in_file": 0}
    squeezed_labels: list[str] = []
    mismatched: list[str] = []

    for entry in manifest:
        label, quote, page = entry["label"], entry["quote"], entry["page"]
        strict_pages = locate_pages(strict_index, quote)
        squeeze_pages = locate_pages(squeeze_index, squash(normalize(quote)))
        strict_v = verdict(strict_pages, page)
        squeeze_v = verdict(squeeze_pages, page)
        in_file = (
            normalize(quote) in rubric_strict
            or squash(normalize(quote)) in rubric_squeezed
        )
        if not in_file:
            counts["not_in_file"] += 1
        if strict_v == "ok" and in_file:
            final = "ok"
        elif squeeze_v == "ok" and in_file:
            final = "ok (разрядка)"
            squeezed_labels.append(label)
        elif squeeze_v == "page_mismatch" or strict_v == "page_mismatch":
            final = "page_mismatch"
            mismatched.append(label)
        else:
            final = "not_found"
        counts[final] = counts.get(final, 0) + 1
        lines.append(
            "{} | {} | {} | {} | {} | {}".format(
                label,
                page,
                ",".join(map(str, strict_pages)) or "-",
                ",".join(map(str, squeeze_pages)) or "-",
                "да" if in_file else "НЕТ",
                final,
            )
        )

    lines.append("")
    lines.append(
        "quotes: {}, ok: {}, ok (разрядка): {}, page mismatch: {}, "
        "not found: {}, нет в файле: {}".format(
            len(manifest),
            counts["ok"],
            counts["ok (разрядка)"],
            counts["page_mismatch"],
            counts["not_found"],
            counts["not_in_file"],
        )
    )
    if squeezed_labels:
        lines.append(
            "разрядка (проверено отдельно, строгая сверка для них not_found): "
            + ", ".join(squeezed_labels)
        )
    if mismatched:
        lines.append("несовпадение страницы: " + ", ".join(mismatched))

    text = "\n".join(lines)
    REPORT.write_text(text + "\n", encoding="utf-8")
    print(text)

    failed = counts["page_mismatch"] or counts["not_found"] or counts["not_in_file"]
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
