# -*- coding: utf-8 -*-
"""Машинная сверка цитат «…» из docs/kb_social_studies_task_type_taxonomy.md.

Проверяются две вещи:

1. каждая цитата в ёлочках дословно есть в текстовом слое PDF (спецификация
   года или демоверсия), в том числе если фразу разрывает граница страниц;
2. цитата находится именно в том документе и на той странице, которые указаны
   в ссылке рядом с ней («2015, стр. 3», «2024 ДЕМО, стр. 15–16»).

Вторая проверка — главная: без неё сверка подтверждает только наличие строки
где-то в корпусе, но не привязку доказательства к году и странице.

Сверка опирается на соглашение документа: ёлочки используются только для
дословных цитат из PDF, поэтому любая строка «…» обязана найтись в источнике,
а ссылка рядом с ней — совпасть с фактическим местом.

Запуск из корня репозитория::

    python scripts/verify_kb_quotes.py
    python scripts/verify_kb_quotes.py --report report.txt
"""
from __future__ import annotations

import argparse
import io
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.download_kb_sources import PdfDoc  # noqa: E402

DOC = Path("docs/kb_social_studies_task_type_taxonomy.md")
CORPUS = Path("corpus_raw/kb_sources/social_studies")
YEARS = tuple(range(2015, 2026))
MARKERS = {"demo": "ДЕМО", "spec": "СПЕЦ"}

QUOTE_RE = re.compile(r"«([^«»]{8,})»")
ELLIPSIS_RE = re.compile(r"…|\.\.\.")
YEAR_RE = re.compile(r"(?<!\d)(20\d\d)(?!\d)")
PAGE_RE = re.compile(r"стр\.\s*(\d{1,2})(?:\s*[–—-]\s*(\d{1,2}))?")
DASH_ONLY_RE = re.compile(r"^\s*[–—-]\s*$")
MIN_SEGMENT = 8

SUMMARY_KEYS = (
    "quotes",
    "unique",
    "ok",
    "block",
    "no_ref",
    "no_ref_allowed",
    "mismatch",
    "missing",
)

# Цитаты без ссылки в документе. Это не цитаты-доказательства, а показ того,
# как выглядит разнесённый по буквам слой PDF (и как он сохраняется в тексте):
# они демонстрируют артефакт вёрстки и потому не привязаны к странице.
ALLOWED_WITHOUT_CITATION = (
    "научно- популярного",
    "д о м а ш н и е х о з я й с т в а",
    "политический режим",
)


@dataclass(frozen=True)
class Citation:
    """Ссылка в документе: год, документ (spec/demo) и страницы."""

    year: int
    kind: str
    pages: tuple[int, ...]

    def as_text(self) -> str:
        pages = "-".join(str(p) for p in self.pages)
        return "%d %s p%s" % (self.year, self.kind, pages)


@dataclass(frozen=True)
class Location:
    """Фактическое место цитаты в PDF (одна страница или две — на стыке)."""

    year: int
    kind: str
    pages: tuple[int, ...]

    def as_text(self) -> str:
        return "%d %s p%s" % (self.year, self.kind, "+".join(str(p) for p in self.pages))


@dataclass
class QuoteResult:
    """Приговор по одной цитате."""

    quote: str
    line: int
    verdict: str
    locations: list[Location] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    context: list[Citation] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    allowed: bool = False

    def describe(self) -> str:
        citations = self.citations or self.context
        return "L%d %s | cited: %s | found: %s | %s" % (
            self.line,
            self.verdict,
            ", ".join(c.as_text() for c in citations) or "-",
            ", ".join(loc.as_text() for loc in self.locations[:3]) or "-",
            re.sub(r"\s+", " ", self.quote)[:90],
        )


def normalize(text: str) -> str:
    """Привести текст PDF и цитаты к сравнимому виду."""
    text = text.replace("\u00ad", "").replace("\u200b", "")
    text = text.replace("ё", "е").replace("Ё", "Е")
    text = re.sub(r"[‐‑‒–—―]", "-", text)
    text = text.replace("«", '"').replace("»", '"')
    text = text.replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip().lower()


def split_segments(quote: str) -> list[str]:
    """Нарезать цитату по многоточию: каждая часть ищется отдельно."""
    parts = (part.strip() for part in ELLIPSIS_RE.split(quote))
    return [part for part in parts if len(part) >= MIN_SEGMENT]


def parse_citations(line: str) -> list[Citation]:
    """Извлечь ссылки «20xx [ДЕМО], стр. N[–M]» из одной строки документа.

    Год и страница могут стоять по разные стороны от цитаты («2016 | … |
    «…» (стр. 6)»), поэтому год берётся ближайший предшествующий странице.
    Диапазон годов («2016–2021, стр. 5») даёт ссылку на каждый год.
    """
    years = [(m.start(), m.end(), int(m.group(1))) for m in YEAR_RE.finditer(line)]
    if not years:
        return []
    groups: list[list[tuple[int, int, int]]] = []
    for item in years:
        if groups and DASH_ONLY_RE.match(line[groups[-1][-1][1] : item[0]]):
            groups[-1].append(item)
        else:
            groups.append([item])

    found: list[Citation] = []
    previous_end = 0
    for match in PAGE_RE.finditer(line):
        earlier = [group for group in groups if group[-1][1] <= match.start()]
        if not earlier:
            previous_end = match.end()
            continue
        group = earlier[-1]
        # Маркер документа может стоять и до года, и после него («2024 ДЕМО,
        # стр. 8» и «ДЕМО 2024, стр. 8»), поэтому вид ищется в окне от
        # предыдущей ссылки до страницы, а не только между годом и «стр.».
        window = line[previous_end : match.start()].upper()
        kind = "demo" if "ДЕМО" in window else "spec"
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        pages = tuple(range(min(first, last), max(first, last) + 1))
        group_years = [year for _, _, year in group]
        for year in range(min(group_years), max(group_years) + 1):
            citation = Citation(year=year, kind=kind, pages=pages)
            if citation not in found:
                found.append(citation)
        previous_end = match.end()
    return found


class PageIndex:
    """Текстовый слой PDF по годам: где именно лежит каждая строка."""

    def __init__(self, pages: dict[tuple[int, str], list[str]]) -> None:
        self._pages = pages
        self._pairs: dict[tuple[int, str, int], str] = {}
        for (year, kind), texts in pages.items():
            for index in range(len(texts) - 1):
                self._pairs[(year, kind, index + 1)] = texts[index] + " " + texts[index + 1]

    @classmethod
    def from_corpus(cls, root: Path, years: Iterable[int] = YEARS) -> "PageIndex":
        pages: dict[tuple[int, str], list[str]] = {}
        for year in years:
            for kind, marker in MARKERS.items():
                base = root / str(year) / "pdf"
                if not base.is_dir():
                    continue
                pdfs = [p for p in sorted(base.glob("*.pdf")) if marker in p.name.upper()]
                if not pdfs:
                    continue
                document = PdfDoc(pdfs[0])
                pages[(year, kind)] = [normalize(text) for text in document.pages]
        return cls(pages)

    def locate(self, needle: str) -> list[Location]:
        """Все места, где строка встречается: страница или склейка двух страниц."""
        needle = normalize(needle)
        if not needle:
            return []
        found: list[Location] = []
        for (year, kind), texts in self._pages.items():
            for number, text in enumerate(texts, start=1):
                if needle in text:
                    found.append(Location(year, kind, (number,)))
        if found:
            return found
        for (year, kind, start), text in self._pairs.items():
            if needle in text:
                found.append(Location(year, kind, (start, start + 1)))
        return found


def _compatible(location: Location, citation: Citation) -> bool:
    return (
        location.year == citation.year
        and location.kind == citation.kind
        and bool(set(location.pages) & set(citation.pages))
    )


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _line_citations(lines: list[str], first: int, last: int) -> list[Citation]:
    found: list[Citation] = []
    for number in range(first, min(last, len(lines)) + 1):
        for citation in parse_citations(lines[number - 1]):
            if citation not in found:
                found.append(citation)
    return found


def _block_citations(lines: list[str], first: int, last: int) -> list[Citation]:
    """Ссылки из блока markdown (абзац или пункт списка) вокруг цитаты."""
    start = first - 1
    while start > 0 and lines[start - 1].strip():
        start -= 1
    end = last - 1
    while end + 1 < len(lines) and lines[end + 1].strip():
        end += 1
    return _line_citations(lines, start + 1, end + 1)


def verify(
    document: str,
    index: "PageIndex",
    no_citation_allowed: Sequence[str] = (),
) -> list[QuoteResult]:
    """Проверить каждую цитату документа и вернуть приговоры по порядку."""
    lines = document.splitlines()
    results: list[QuoteResult] = []
    for match in QUOTE_RE.finditer(document):
        quote = match.group(1)
        first = _line_of(document, match.start())
        last = _line_of(document, match.end())
        citations = _line_citations(lines, first, last)
        context = _block_citations(lines, first, last)

        segments = split_segments(quote)
        locations: list[Location] = []
        hits: list[list[Location]] = []
        missing: list[str] = []
        for segment in segments:
            found = index.locate(segment)
            hits.append(found)
            if not found:
                missing.append(segment)
                continue
            for location in found:
                if location not in locations:
                    locations.append(location)

        result = QuoteResult(
            quote=quote,
            line=first,
            verdict="ok",
            locations=locations,
            citations=citations,
            context=context,
            missing=missing,
        )
        note = re.sub(r"\s+", " ", quote)
        result.allowed = any(marker in note for marker in no_citation_allowed)

        if missing:
            result.verdict = "missing"
        elif not context:
            result.verdict = "no_ref"
        elif all(
            any(_compatible(location, citation) for location in found for citation in citations)
            for found in hits
        ):
            result.verdict = "ok"
        elif all(
            any(_compatible(location, citation) for location in found for citation in context)
            for found in hits
        ):
            result.verdict = "block"
        else:
            result.verdict = "mismatch"
        results.append(result)
    return results


def verify_file(
    path: Path,
    index: "PageIndex",
    no_citation_allowed: Sequence[str] = (),
) -> list[QuoteResult]:
    return verify(io.open(path, encoding="utf-8").read(), index, no_citation_allowed)


def summarize(results: Iterable[QuoteResult]) -> dict[str, int]:
    results = list(results)
    stats = {key: 0 for key in SUMMARY_KEYS}
    stats["quotes"] = len(results)
    stats["unique"] = len({re.sub(r"\s+", " ", item.quote) for item in results})
    for item in results:
        if item.verdict == "no_ref":
            stats["no_ref_allowed" if item.allowed else "no_ref"] += 1
        else:
            stats[item.verdict] += 1
    return stats


def load_index(root: Path = CORPUS, years: Iterable[int] = YEARS) -> PageIndex:
    return PageIndex.from_corpus(root, years)


def build_report(results: Sequence[QuoteResult]) -> list[str]:
    stats = summarize(results)
    lines = [
        "quotes: %d, unique: %d" % (stats["quotes"], stats["unique"]),
        "ok: %d, block: %d, no_ref: %d (allowlisted %d)"
        % (stats["ok"], stats["block"], stats["no_ref"], stats["no_ref_allowed"]),
        "page mismatch: %d" % stats["mismatch"],
        "not found in PDF: %d" % stats["missing"],
        "",
    ]
    for verdict in ("mismatch", "missing", "block", "no_ref"):
        for item in results:
            if item.verdict == verdict and not (verdict == "no_ref" and item.allowed):
                lines.append(item.describe())
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--doc", type=Path, default=DOC, help="документ с цитатами")
    parser.add_argument("--corpus", type=Path, default=CORPUS, help="корень корпуса PDF")
    parser.add_argument("--report", type=Path, default=None, help="куда сохранить отчёт")
    args = parser.parse_args(argv)

    index = load_index(args.corpus)
    results = verify_file(args.doc, index, ALLOWED_WITHOUT_CITATION)
    lines = build_report(results)
    text = "\n".join(lines)
    print(text)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf-8")
    stats = summarize(results)
    return 0 if not (stats["mismatch"] or stats["missing"] or stats["no_ref"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
