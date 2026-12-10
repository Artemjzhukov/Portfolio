# -*- coding: utf-8 -*-
"""Тесты машинной сверки цитат «…» (scripts/verify_kb_quotes.py).

Проверяется чистая логика без PDF: разбор ссылок «год, стр. N» из строки,
нарезка цитаты по «…» и приговор по каждой цитате (ok / block / mismatch /
no_ref / missing) на подставном индексе страниц.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from scripts.verify_kb_quotes import (
    SUMMARY_KEYS,
    Citation,
    Location,
    parse_citations,
    split_segments,
    summarize,
    verify,
)


class FakeIndex:
    """Индекс страниц, в котором цитаты уже «найдены» в заданных местах."""

    def __init__(self, mapping: dict[str, list[Location]]) -> None:
        self.mapping = mapping

    def locate(self, needle: str) -> list[Location]:
        return list(self.mapping.get(needle, []))


# --- разбор ссылок ---------------------------------------------------------


def test_parse_citations_spec_page_range() -> None:
    found = parse_citations("  - 2015, стр. 3–4: «Завершает работу…»")
    assert found == [Citation(year=2015, kind="spec", pages=(3, 4))]


def test_parse_citations_demo_table_row() -> None:
    found = parse_citations("| `text_x` | 2024 ДЕМО, стр. 7, зад. 17 | «В чём…» |")
    assert found == [Citation(year=2024, kind="demo", pages=(7,))]


def test_parse_citations_year_before_quote_page_after() -> None:
    found = parse_citations("| 2016 | Сдвиг нумерации | «в результате перегруппировки» (стр. 6) |")
    assert found == [Citation(year=2016, kind="spec", pages=(6,))]


def test_parse_citations_demo_page_range() -> None:
    found = parse_citations("другая рубрика — 2024 ДЕМО, стр. 15–16, а не К1–К4.")
    assert found == [Citation(year=2024, kind="demo", pages=(15, 16))]


def test_parse_citations_year_range_gives_each_year() -> None:
    found = parse_citations("| 2016–2021 | спец. 2016–2021, стр. 5 |")
    years = sorted({c.year for c in found})
    assert years == [2016, 2017, 2018, 2019, 2020, 2021]
    assert all(c.kind == "spec" and c.pages == (5,) for c in found)


def test_parse_citations_page_without_year_is_ignored() -> None:
    assert parse_citations("(стр. 6) — год в предыдущем абзаце") == []


def test_parse_citations_no_citation() -> None:
    assert parse_citations("`essay_mini` — закрытый тип, см. **D3**.") == []


# --- нарезка цитаты -------------------------------------------------------


def test_split_segments_on_ellipsis() -> None:
    assert split_segments("Завершает работу … по одной из пяти") == [
        "Завершает работу",
        "по одной из пяти",
    ]


def test_split_segments_drops_short_parts() -> None:
    assert split_segments("ааа … ббббббббб") == ["ббббббббб"]


# --- приговоры ------------------------------------------------------------


def test_verify_ok_when_page_matches() -> None:
    index = FakeIndex({"Цитата номер один в PDF": [Location(2015, "spec", (3,))]})
    results = verify("- 2015, стр. 3: «Цитата номер один в PDF»\n", index)
    assert [r.verdict for r in results] == ["ok"]


def test_verify_mismatch_when_page_differs() -> None:
    index = FakeIndex({"Цитата номер один в PDF": [Location(2023, "spec", (4,))]})
    results = verify("- 2022, стр. 5: «Цитата номер один в PDF»\n", index)
    assert [r.verdict for r in results] == ["mismatch"]


def test_verify_mismatch_when_document_kind_differs() -> None:
    index = FakeIndex({"Цитата номер один в PDF": [Location(2024, "spec", (7,))]})
    results = verify("- 2024 ДЕМО, стр. 7: «Цитата номер один в PDF»\n", index)
    assert [r.verdict for r in results] == ["mismatch"]


def test_verify_block_when_citation_is_on_another_line() -> None:
    doc = "- пункт списка: «Цитата номер два в PDF»,\n  а ссылка ниже — 2024 ДЕМО, стр. 7.\n"
    index = FakeIndex({"Цитата номер два в PDF": [Location(2024, "demo", (7,))]})
    results = verify(doc, index)
    assert [r.verdict for r in results] == ["block"]


def test_verify_no_ref_and_allowlist() -> None:
    doc = "слой PDF: «д о м а ш н и е х о з я й с т в а» сохранён как есть\n"
    index = FakeIndex({"д о м а ш н и е х о з я й с т в а": [Location(2024, "demo", (7,))]})
    plain = verify(doc, index)
    assert [r.verdict for r in plain] == ["no_ref"]
    assert plain[0].allowed is False

    allowed = verify(doc, index, no_citation_allowed=("о з я й с т в а",))
    assert allowed[0].allowed is True


def test_verify_missing_when_quote_absent_from_pdf() -> None:
    results = verify("- 2015, стр. 3: «Нет такой строки нигде»\n", FakeIndex({}))
    assert [r.verdict for r in results] == ["missing"]


def test_verify_all_segments_must_be_found() -> None:
    index = FakeIndex({"первый сегмент цитаты": [Location(2015, "spec", (3,))]})
    results = verify("- 2015, стр. 3: «первый сегмент цитаты … второй сегмент»\n", index)
    assert [r.verdict for r in results] == ["missing"]


def test_summarize_counts_and_verdicts() -> None:
    index = FakeIndex(
        {
            "Цитата номер один в PDF": [Location(2015, "spec", (3,))],
            "д о м а ш н и е х о з я й с т в а": [Location(2024, "demo", (7,))],
        }
    )
    doc = (
        "- 2015, стр. 3: «Цитата номер один в PDF»\n"
        "\n"
        "- 2015, стр. 3: «Цитата номер один в PDF»\n"
        "\n"
        "слой PDF: «д о м а ш н и е х о з я й с т в а»\n"
    )
    stats = summarize(verify(doc, index, no_citation_allowed=("х о з я",)))
    assert set(stats) >= set(SUMMARY_KEYS)
    assert stats["quotes"] == 3
    assert stats["unique"] == 2
    assert stats["ok"] == 2
    assert stats["no_ref_allowed"] == 1
    assert stats["mismatch"] == 0
    assert stats["missing"] == 0


CORPUS = Path("corpus_raw/kb_sources/social_studies")
TAXONOMY = Path("docs/kb_social_studies_task_type_taxonomy.md")


@pytest.mark.skipif(
    not (CORPUS.exists() and TAXONOMY.exists()),
    reason="нет локального корпуса PDF или документа таксономии",
)
def test_taxonomy_document_has_no_page_mismatch() -> None:
    """Регресс-тест документа: все цитаты на заявленных страницах."""
    from scripts.verify_kb_quotes import ALLOWED_WITHOUT_CITATION, load_index, verify_file

    index = load_index(CORPUS)
    results = verify_file(TAXONOMY, index, no_citation_allowed=ALLOWED_WITHOUT_CITATION)
    stats = summarize(results)
    assert stats["mismatch"] == 0, [r.describe() for r in results if r.verdict == "mismatch"]
    assert stats["missing"] == 0, [r.describe() for r in results if r.verdict == "missing"]
    assert stats["no_ref"] == 0, [r.describe() for r in results if r.verdict == "no_ref"]
