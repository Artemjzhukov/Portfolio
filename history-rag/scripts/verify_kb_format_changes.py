#!/usr/bin/env python
"""Постраничная сверка записей `*_format_changes.json` с PDF-источниками ФИПИ.

Что проверяется для каждой записи (без доверия к ручной разметке документа):

1. каждый путь `corpus_raw/...pdf` из `citation` существует и открывается
   (2024/2025 берутся из zip-архива ФИПИ — они не распакованы);
2. каждый номер страницы из `citation` («стр. N») существует в документе;
3. каждая цитата в «ёлочках» из `description_ru` встречается дословно на
   цитируемых страницах (после нормализации пробелов и переносов `сло- во`);
4. заголовок «Изменения в КИМ <год> года по сравнению с КИМ <год-1>» на
   цитируемых страницах совпадает с `year_from`/`year_to`;
5. `year_to - year_from == 1` (запись описывает ровно один переход).

Вердикты: ``approved`` (всё сошлось), ``needs_revision`` (цитата, страница или
годы не сходятся), ``rejected`` (источник недоступен).

Примеры::

    python scripts/verify_kb_format_changes.py --subject history
    python scripts/verify_kb_format_changes.py --subject history --json out.json
    python scripts/verify_kb_format_changes.py --subject history --only 5,12
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.kb_schemas import FormatChangeRegistry  # noqa: E402

SOURCES = ROOT / "corpus_raw" / "kb_sources"
HYPHEN_BREAK_RE = re.compile(r"(\w)-\s+(\w)")
SOFT_HYPHEN_RE = re.compile(r"-\s*")
QUOTE_RE = re.compile(r"«([^»]{12,})»")
CITATION_RE = re.compile(
    r"(?P<doc>corpus_raw/[^,+;]+?\.zip\s*::\s*[^,+;]+?\.pdf|corpus_raw/[^,+;]+?\.pdf)"
    r"|стр\.\s*(?P<page>\d+)",
    re.I,
)
CHANGES_HEADER_RE = re.compile(
    r"Изменения в КИМ\s*(?:\w+\s+)?(\d{4})\s*(?:года|г\.)?\s*"
    r"(?:по\s+сравнению\s+с|в\s+сравнении\s+с)\s*(?:КИМ\s*)?(?:\w+\s+)?(\d{4})",
    re.I,
)
TYPO_MAP = str.maketrans(
    {
        "«": '"', "»": '"', "“": '"', "”": '"', "„": '"',
        "–": "-", "—": "-", "−": "-", "ё": "е", "Ё": "Е",
    }
)


def flatten(text: str) -> str:
    """Нормализация извлечённого текста и цитаты: пробелы + переносы слов."""
    text = re.sub(r"\s+", " ", text or "")
    return HYPHEN_BREAK_RE.sub(r"\1\2", text)


def typographic(text: str) -> str:
    """Сравнение «с точностью до типографики»: кавычки, тире, ё/е."""
    return text.translate(TYPO_MAP)


def doc_label(rel_path: str) -> str:
    """Короткое имя документа для отчёта: путь PDF или член zip-архива."""
    _, _, member = rel_path.partition("::")
    return member or Path(rel_path).name


def _doc_year(rel_path: str) -> int | None:
    """Год документа из пути: .../history/2016/pdf/x.pdf или .../history/2024_*.zip."""
    match = re.search(r"history[/\\](\d{4})", rel_path)
    return int(match.group(1)) if match else None


ELLIPSIS_RE = re.compile(r"…+")


def quote_parts(fragment: str) -> list[str]:
    """Делит цитату по многоточиям: каждая часть должна найтись дословно и по порядку."""
    parts = [flatten(chunk) for chunk in ELLIPSIS_RE.split(fragment)]
    return [part.strip(" ,;:-") for part in parts if len(part.strip(" ,;:-")) >= 3]


class Evidence:
    """Склеенный текст цитируемых страниц с обратным отображением offset -> страница."""

    def __init__(self) -> None:
        self.text = ""
        self._marks: list[tuple[int, str, int]] = []

    def add(self, doc: str, page: int, text: str) -> None:
        self._marks.append((len(self.text), doc, page))
        self.text += (" " if self.text else "") + text

    def page_at(self, offset: int) -> int:
        page = self._marks[0][2] if self._marks else 0
        for start, _doc, number in self._marks:
            if start <= offset:
                page = number
            else:
                break
        return page


def _drop(text: str, pattern: re.Pattern) -> tuple[str, list[int]]:
    """Удаляет совпадения, сохраняя карту «нормализованный индекс -> исходный»."""
    pieces: list[str] = []
    origin: list[int] = []
    last = 0
    for match in pattern.finditer(text):
        pieces.append(text[last:match.start()])
        origin.extend(range(last, match.start()))
        last = match.end()
    pieces.append(text[last:])
    origin.extend(range(last, len(text)))
    return "".join(pieces), origin


def verbatim(text: str) -> tuple[str, list[int]]:
    return text, list(range(len(text)))


def typographic_only(text: str) -> tuple[str, list[int]]:
    return typographic(text), list(range(len(text)))


def dehyphenated(text: str) -> tuple[str, list[int]]:
    """«сло- во» и «причинно- следственных» сводятся к одной форме с обеих сторон."""
    return _drop(typographic(text), SOFT_HYPHEN_RE)


TIERS = (
    ("дословно", verbatim),
    ("типографика (кавычки/тире/ё)", typographic_only),
    ("дефисный перенос", dehyphenated),
)


def match_quote(parts: list[str], evidence: Evidence) -> tuple[str | None, list[int]]:
    """Ищет части цитаты по порядку по трём уровням строгости. -> (уровень, страницы)."""
    for label, normalize in TIERS:
        stream, origin = normalize(evidence.text)
        wanted = [normalize(part)[0] for part in parts]
        position = 0
        pages: list[int] = []
        for part in wanted:
            index = stream.find(part, position)
            if index < 0:
                break
            pages.append(evidence.page_at(origin[index]))
            position = index + len(part)
        else:
            return label, sorted(set(pages))
    return None, []


def _zip_member_name(info: zipfile.ZipInfo) -> str:
    """ФИПИ кладёт имена в cp866 без UTF-8 флага (см. scripts/download_kb_sources.py)."""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
    except UnicodeEncodeError:
        return info.filename
    for encoding in ("cp866", "cp1251", "utf-8"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return info.filename


class PdfSource:
    """PDF по пути `corpus_raw/...` — с диска либо из zip-архива ФИПИ.

    Поддерживаются обе формы citation: ``.../2023/pdf/X.pdf`` и
    ``.../2024_history_is_11_2024.zip::X.pdf`` (2024/2025 не распакованы).
    """

    _cache: dict[str, list[str]] = {}

    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self.archive_part, _, self.member = rel_path.partition("::")
        self.path = ROOT.joinpath(*Path(self.archive_part).parts)

    @property
    def label(self) -> str:
        return self.member or self.path.name

    def pages(self) -> list[str]:
        key = self.rel_path
        if key not in self._cache:
            self._cache[key] = self._load()
        return self._cache[key]

    def _load(self) -> list[str]:
        from pypdf import PdfReader  # локальный импорт: скрипту не нужен API-рантайм

        def read(blob_or_path) -> list[str]:
            reader = PdfReader(blob_or_path)
            return [flatten(page.extract_text()) for page in reader.pages]

        if self.path.is_file() and not self.member:
            return read(str(self.path))
        year = Path(self.archive_part).parts[3]
        archives = [self.path] if self.member and self.path.is_file() else sorted(
            (SOURCES / "history").glob(f"{year}_*.zip")
        )
        for archive in archives:
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    if Path(_zip_member_name(info)).name != self.label:
                        continue
                    return read(io.BytesIO(zf.read(info)))
        raise FileNotFoundError(f"{self.rel_path}: нет файла и нет члена в {year}_*.zip")


@dataclass
class PageClaim:
    doc: str
    page: int


@dataclass
class Verdict:
    number: int
    year_from: int
    year_to: int
    aspect: str
    status: str = "approved"  # approved | needs_revision | rejected
    claims: list[PageClaim] = field(default_factory=list)
    page_counts: dict[str, int] = field(default_factory=dict)
    quotes: list[dict] = field(default_factory=list)
    header: dict | None = None
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def problem(self, text: str) -> None:
        self.problems.append(text)
        if self.status == "approved":
            self.status = "needs_revision"

    def reject(self, text: str) -> None:
        self.problems.append(text)
        self.status = "rejected"


def parse_citation(citation: str) -> tuple[list[PageClaim], list[str]]:
    """Пути PDF и привязанные к ним страницы. Возвращает (claims, оговорки)."""
    claims: list[PageClaim] = []
    warnings: list[str] = []
    matches = list(CITATION_RE.finditer(citation))
    docs = [
        re.sub(r"\s*::\s*", "::", match.group("doc").strip())
        for match in matches
        if match.group("doc")
    ]
    by_year = {_doc_year(doc): doc for doc in docs if _doc_year(doc)}
    current: str | None = None
    for match in matches:
        if match.group("doc"):
            current = re.sub(r"\s*::\s*", "::", match.group("doc").strip())
            continue
        if current is None:
            warnings.append(f"«стр. {match.group('page')}» без указания документа")
            continue
        doc = current
        tail = re.split(
            r"стр\.|\+", citation[match.end():match.end() + 60]
        )[0]
        if "обеих" not in tail.lower():
            named = re.search(
                r"(?:спецификаци\w*|КИМ|варианта)\s+(?:ЕГЭ\s+)?(\d{4})", tail, re.I
            )
            target = by_year.get(int(named.group(1))) if named else None
            if target and target != doc:
                doc = target
                warnings.append(
                    f"«стр. {match.group('page')}» отнесена к {doc_label(doc)} "
                    "по тексту citation"
                )
        claims.append(PageClaim(doc, int(match.group("page"))))
    if "обеих" in citation.lower() and len({c.doc for c in claims}) == 1:
        warnings.append("citation говорит «обеих спецификаций», но второй документ не назван путём")
    return claims, warnings


def verify_one(number: int, record, sources: Path) -> Verdict:
    verdict = Verdict(number, record.year_from, record.year_to, record.aspect)
    claims, warnings = parse_citation(record.citation)
    verdict.claims = claims
    verdict.notes.extend(warnings)

    if not claims:
        verdict.reject("в citation нет ни одного «<pdf>, стр. N»")
        return verdict
    if record.year_to - record.year_from != 1:
        verdict.problem(f"интервал {record.year_from}..{record.year_to} — не один переход")

    available: dict[str, list[str]] = {}
    for claim in claims:
        if claim.doc in available:
            continue
        try:
            available[claim.doc] = PdfSource(claim.doc).pages()
        except Exception as exc:  # noqa: BLE001 - недоступный источник = rejected
            verdict.reject(f"{claim.doc}: {type(exc).__name__}: {exc}")
            continue
        verdict.page_counts[claim.doc] = len(available[claim.doc])
    for claim in claims:
        pages = available.get(claim.doc)
        if pages and claim.page > len(pages):
            verdict.problem(f"{doc_label(claim.doc)}: стр. {claim.page} > {len(pages)} страниц")
    if not available:
        return verdict

    cited = [
        (c, available[c.doc][c.page - 1])
        for c in claims
        if c.doc in available and 1 <= c.page <= len(available[c.doc])
    ]
    evidence = Evidence()
    seen: set[tuple[str, int]] = set()
    for claim, text in cited:
        if (claim.doc, claim.page) in seen:
            continue
        seen.add((claim.doc, claim.page))
        evidence.add(claim.doc, claim.page, text)
    if not evidence.text.strip():
        verdict.problem("цитируемые страницы пусты при извлечении текста")

    for fragment in QUOTE_RE.findall(record.description_ru):
        parts = quote_parts(fragment)
        if not parts:
            continue
        tier, pages = match_quote(parts, evidence)
        entry: dict = {
            "quote": flatten(fragment)[:90],
            "parts": len(parts),
            "pages": pages,
            "tier": tier,
        }
        if tier is None:
            entry["missing_part"] = next(
                (part for part in parts if part not in evidence.text), parts[-1]
            )[:80]
            verdict.problem(
                f"цитата не найдена ни дословно, ни по типографике: «{parts[0][:60]}…» "
                f"({len(parts)} фрагм.)"
            )
        elif tier != "дословно":
            verdict.notes.append(f"цитата совпала «{tier}»: {parts[0][:60]!r}")
        verdict.quotes.append(entry)

    headers = []
    for claim, text in cited:
        for match in CHANGES_HEADER_RE.finditer(text):
            headers.append(
                {
                    "doc": claim.doc,
                    "page": claim.page,
                    "year_from": int(match.group(2)),
                    "year_to": int(match.group(1)),
                }
            )
    wanted_pair = (record.year_from, record.year_to)
    exact = [
        item for item in headers
        if (item["year_from"], item["year_to"]) == wanted_pair
    ]
    foreign = [item for item in headers if item["year_to"] == record.year_to and item not in exact]
    if exact:
        verdict.header = {"year_from": wanted_pair[0], "year_to": wanted_pair[1]}
    elif foreign:
        bad = foreign[0]
        verdict.header = {"year_from": bad["year_from"], "year_to": bad["year_to"]}
        verdict.problem(
            f"на {doc_label(bad['doc'])} стр. {bad['page']} заголовок "
            f"{bad['year_from']}→{bad['year_to']}, а запись — {record.year_from}→{record.year_to}"
        )
    else:
        verdict.notes.append("на цитируемых страницах нет заголовка раздела изменений")

    if record.status != "official":
        verdict.notes.append(
            f"status={record.status}: повышение до `official` — отдельный акт "
            "(docs/kb_history_format_changes_official_review.md), не этот скрипт"
        )
    return verdict


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Постраничная сверка format_changes с PDF ФИПИ.")
    parser.add_argument("--subject", default="history")
    parser.add_argument("--kb", type=Path, default=None)
    parser.add_argument("--only", default=None, help="номера записей через запятую (1-based)")
    parser.add_argument("--json", type=Path, default=None, help="куда сохранить отчёт")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    kb_path = args.kb or ROOT / "data" / "kb" / f"{args.subject}_format_changes.json"
    registry = FormatChangeRegistry.model_validate_json(kb_path.read_text(encoding="utf-8"))
    wanted = {int(x) for x in args.only.split(",") if x.strip()} if args.only else None

    verdicts = [
        verify_one(number, record, SOURCES)
        for number, record in enumerate(registry.changes, 1)
        if not wanted or number in wanted
    ]
    counts = {"approved": 0, "needs_revision": 0, "rejected": 0}
    for verdict in verdicts:
        counts[verdict.status] += 1

    print(f"{'#':>3}  {'годы':>9}  {'aspect':<21} {'verdict':<14} evidence")
    for v in verdicts:
        evidence = "; ".join(f"{doc_label(c.doc)} стр. {c.page}" for c in v.claims)
        print(f"{v.number:>3}  {v.year_from}→{v.year_to}  {v.aspect:<21} {v.status:<14} {evidence}")
        for problem in v.problems:
            print(f"        ! {problem}")
        for note in v.notes:
            print(f"        · {note}")
    print(
        f"\napproved={counts['approved']} needs_revision={counts['needs_revision']} "
        f"rejected={counts['rejected']} (всего {len(verdicts)})"
    )

    if args.json:
        payload = [
            {
                "number": v.number,
                "years": f"{v.year_from}→{v.year_to}",
                "aspect": v.aspect,
                "status": v.status,
                "evidence": [{"doc": c.doc, "page": c.page} for c in v.claims],
                "page_counts": v.page_counts,
                "quotes": v.quotes,
                "header": v.header,
                "problems": v.problems,
                "notes": v.notes,
            }
            for v in verdicts
        ]
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"json -> {args.json}")

    return 1 if counts["needs_revision"] or counts["rejected"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

