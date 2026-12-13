"""Машинное подтверждение §1.1 плана: лестница 25.1–25.3 в ДЕМО 2023–2025 одна и та же.

Способ: из каждой демоверсии по якорям вырезаются те же 9 ступеней, что лежат в
рубрике; из текста удаляются все пробелы (вёрстка PDF различается: переносы,
разрядка букв, «причинно- следственные», «и(или)» — это не расхождения правил),
после чего считается sha1. Дополнительно ступени файла ``task_25_2024.json``
сверяются со ступенями PDF 2024 — так рубрика связана с источником не на словах.

Канонизация для сравнения годов убирает ровно две известные разницы 2023 г.:

* «сущность» (2023) против «сущности» (2024–2025) — ступень 25.1-1;
* отсутствие запятой перед «И/ИЛИ» («словосочетании И/ИЛИ») — ступень 25.1-0.

Любое другое расхождение — провал проверки. В отчёте видны и «сырые» sha1 по
годам, поэтому видно, где разница вёрстки, а где текст.

Запуск из корня репозитория (нужен локальный `corpus_raw/`, в git его нет)::

    python scripts/verify_rubric25_cross_year.py
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from scripts.download_kb_sources import PdfDoc  # noqa: E402
from scripts.verify_kb_quotes import normalize  # noqa: E402

CORPUS = PROJECT / "corpus_raw/kb_sources/social_studies"
RUBRIC = PROJECT / "data/criteria/social_studies/task_25_2024.json"
REPORT = PROJECT / "scripts/verify_rubric25_cross_year.txt"
YEARS = (2023, 2024, 2025)
TAIL = "содержащих неточности/ошибки"
KNOWN = {
    "25.1-0": "в 2023 г. нет запятой перед «И/ИЛИ» («словосочетании И/ИЛИ»)",
    "25.1-1": "в 2023 г. «сущность» вместо «сущности»",
}


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def canon(text: str) -> str:
    """Нормализовать вёрстку и две известные разницы 2023 г."""
    value = squash(normalize(text))
    value = value.replace("сущности", "сущность")  # 25.1-1
    value = value.replace(",и/или", "и/или")  # 25.1-0
    return value


def digest(text: str, *, canonical: bool = True) -> str:
    payload = canon(text) if canonical else squash(normalize(text))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:10]


def span(text: str, start: str, end: str) -> str:
    i = text.index(start)
    j = text.index(end, i) + len(end)
    return flat(text[i:j])


def demo_text(year: int) -> str:
    base = CORPUS / str(year) / "pdf"
    pdfs = [p for p in sorted(base.glob("*.pdf")) if "ДЕМО" in p.name.upper()]
    if not pdfs:
        raise SystemExit(f"нет демоверсии за {year} г. в {base}")
    return flat("\n".join(PdfDoc(pdfs[0]).pages))


def rungs(text: str) -> dict[str, str]:
    """Вырезать 9 ступеней по якорям; якоря одинаковы во всех годах."""
    one = "В соответствии с требованиями конкретного задания правильно приведён только один пример"
    i_one = text.index(one)
    j_one = text.index(TAIL, text.index("два-три примера", i_one)) + len(TAIL)
    return {
        "25.1-2": span(text, "Приведено корректное обоснование с опорой", "объектов/процессов"),
        "25.1-1": span(
            text, "Приведено в целом корректное обоснование с опорой", "объектов/процессов"
        ),
        "25.1-0": span(text, "Все иные ситуации, включая обоснование", "на бытовом уровне"),
        "25.2-1": span(text, "Дан правильный ответ на вопрос:", "при отсутствии неверных позиций"),
        "25.2-0": span(
            text,
            "Все иные ситуации, включая отсутствие данного в явном виде",
            "как самостоятельный элемент",
        ),
        "25.3-3": span(
            text,
            "В соответствии с требованиями конкретного задания правильно приведены три примера",
            TAIL,
        ),
        "25.3-2": span(
            text,
            "В соответствии с требованиями конкретного задания правильно приведены только два примера",
            TAIL,
        ),
        "25.3-1": flat(text[i_one:j_one]),
        "25.3-0": span(text, "Все иные ситуации, не соответствующие правилам", "выставления 3, 2 и 1 балла"),
    }


def rubric_rungs() -> dict[str, str]:
    payload = json.loads(RUBRIC.read_text(encoding="utf-8"))
    by_code = {criterion["criterion_id"]: criterion for criterion in payload["criteria"]}
    out: dict[str, str] = {}
    for code, prefix in (("K1", "25.1"), ("K2", "25.2"), ("K3", "25.3")):
        for rung in by_code[code]["deduction_ladder"]:
            out[f"{prefix}-{rung['points']}"] = rung["condition_ru"]
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    extracted = {year: rungs(demo_text(year)) for year in YEARS}
    from_file = rubric_rungs()
    labels = sorted(extracted[YEARS[0]], key=lambda label: (label[:4], -int(label.split("-")[1])))

    lines = [
        "ступень | "
        + " | ".join(f"{year} sha1" for year in YEARS)
        + " | файл == PDF 2024 | вердикт"
    ]
    failures: list[str] = []
    known_hits: list[str] = []
    linked_count = 0

    for label in labels:
        raw = {year: digest(extracted[year][label], canonical=False) for year in YEARS}
        canonical = {year: digest(extracted[year][label]) for year in YEARS}
        linked = label in from_file and digest(from_file[label]) == canonical[2024]
        linked_count += int(linked)
        if not linked:
            failures.append(f"{label}: ступень в файле не совпала с PDF 2024")

        verdict = "ok"
        if not linked:
            verdict = "файл != PDF 2024"
        elif raw[2023] != raw[2024] or raw[2025] != raw[2024]:
            if label in KNOWN and canonical[2023] == canonical[2024] == canonical[2025]:
                verdict = "ok (известное расхождение 2023)"
                known_hits.append(f"{label}: {KNOWN[label]}")
            else:
                verdict = "РАСХОЖДЕНИЕ"
                failures.append(f"{label}: редакции 2023/2024/2025 расходятся сверх известного")

        lines.append(
            "{} | {} | {} | {} | {} | {}".format(
                label,
                raw[2023],
                raw[2024],
                raw[2025],
                "да" if linked else "НЕТ",
                verdict,
            )
        )

    lines.append("")
    lines.append(
        "ступеней: {}, сверено с файлом: {}, известных расхождений: {}, провалов: {}".format(
            len(labels), linked_count, len(known_hits), len(failures)
        )
    )
    for note in known_hits:
        lines.append("допустимо: " + note)
    for failure in failures:
        lines.append("ОШИБКА: " + failure)

    text = "\n".join(lines)
    REPORT.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
