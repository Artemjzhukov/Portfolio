#!/usr/bin/env python
"""Скачивание официальных архивов КИМ ФИПИ и извлечение фактов для KB.

Обязательные свойства (по требованию задачи):
- журналирование: каждая попытка пишется в ``downloads.jsonl`` (append-only),
  итоговое состояние — в ``manifest.json``;
- checksum: sha256 каждого файла, sidecar ``<file>.sha256`` и запись в манифесте;
- resume: уже скачанный и совпадающий по sha256 файл не качается повторно;
- ничего не пишет в ``data/kb/*.json`` и ничего не меняет в ``app/``.

Примеры::

    python scripts/download_kb_sources.py --subject history --years 2015-2023 --dry-run
    python scripts/download_kb_sources.py --subject history --years 2015-2023
    python scripts/download_kb_sources.py --subject history --years 2024 --force
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import io
import json
import re
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import requests
from pypdf import PdfReader

DEMO_PAGE = "https://fipi.ru/ege/demoversii-specifikacii-kodifikatory"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# Соответствие предмета и подписи ссылки на странице ФИПИ.
SUBJECT_ALIASES = {
    "history": ("История",),
    "social_studies": ("Обществознание",),
}

# Резервные URL (проверены в docs/kb_source_inventory.md). Нужны, если
# автообнаружение по HTML не сработало: имя файла у ФИПИ неоднородно
# (например 2021 — ``is-ege-2021.zip``).
FALLBACK_URLS = {
    "history": {
        2015: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2015/is_11_2015.zip",
        2016: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2016/is_11_2016.zip",
        2017: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2017/is_ege_2017.zip",
        2018: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2018/is_ege_2018.zip",
        2019: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2019/is_ege_2019.zip",
        2020: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2020/is_ege_2020.zip",
        2021: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2021/is-ege-2021.zip",
        2022: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2022/is_11_2022.zip",
        2023: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2023/is_11_2023.zip",
        2024: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2024/is_11_2024.zip",
        2025: "https://doc.fipi.ru/ege/demoversii-specifikacii-kodifikatory/2025/is_11_2025.zip",
    },
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_years(spec: str) -> list[int]:
    """'2015-2023' | '2015,2017' | '2024' -> список лет по возрастанию."""
    years: set[int] = set()
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            start, end = chunk.split("-", 1)
            lo, hi = int(start), int(end)
            if hi < lo:
                lo, hi = hi, lo
            years.update(range(lo, hi + 1))
        else:
            years.add(int(chunk))
    return sorted(years)


class Journal:
    """Append-only JSONL журнал событий (потокобезопасный)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, **payload: object) -> None:
        record = {"ts": now_iso(), "event": event, **payload}
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()


@dataclass
class YearRecord:
    subject: str
    year: int
    url: str = ""
    url_source: str = ""
    status: str = "pending"  # pending|downloaded|skipped|cached|failed
    http_status: Optional[int] = None
    bytes: Optional[int] = None
    sha256: Optional[str] = None
    file: Optional[str] = None
    attempts: int = 0
    error: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    pdfs: list[dict] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.subject}:{self.year}"

    def as_dict(self) -> dict:
        return {
            "subject": self.subject,
            "year": self.year,
            "url": self.url,
            "url_source": self.url_source,
            "status": self.status,
            "http_status": self.http_status,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "file": self.file,
            "attempts": self.attempts,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "pdfs": self.pdfs,
        }


def write_manifest(path: Path, records: dict[str, YearRecord]) -> None:
    """Атомарная запись манифеста (tmp + os.replace)."""
    payload = {
        "updated_at": now_iso(),
        "generator": "scripts/download_kb_sources.py",
        "records": {k: r.as_dict() for k, r in sorted(records.items())},
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def normalize_https(url: str) -> str:
    """ФИПИ по http таймаутит (WinError 10060) — принудительно https."""
    if url.startswith("http://"):
        return "https://" + url[len("http://") :]
    return url


def discover_links(subject: str, timeout: int) -> dict[int, str]:
    """Достаёт ссылки на архивы по годам со страницы демоверсий ФИПИ."""
    aliases = SUBJECT_ALIASES[subject]
    resp = requests.get(DEMO_PAGE, headers={"User-Agent": UA}, timeout=timeout)
    resp.raise_for_status()
    html = resp.text

    # Разбиваем страницу на годовые секции по заголовкам.
    sections: list[tuple[int, str]] = []
    for match in re.finditer(r"Демоверсии, спецификации, кодификаторы[^\d]{0,40}(\d{4})", html):
        sections.append((int(match.group(1)), match.start()))

    found: dict[int, str] = {}
    for idx, (year, start) in enumerate(sections):
        end = sections[idx + 1][1] if idx + 1 < len(sections) else len(html)
        chunk = html[start:end]
        for anchor in re.finditer(r'<a[^>]+href="([^"]+\.zip)"[^>]*>(.*?)</a>', chunk, re.S):
            href, label = anchor.group(1), re.sub(r"<[^>]+>", "", anchor.group(2))
            if any(alias.lower() in label.lower() for alias in aliases):
                found[year] = normalize_https(href)
                break
    return found


def download_year(
    record: YearRecord,
    out_dir: Path,
    journal: Journal,
    *,
    timeout: int,
    retries: int,
    force: bool,
) -> YearRecord:
    """Скачивает один архив с checksum, retry и resume-проверкой."""
    record.started_at = now_iso()
    dest_dir = out_dir / record.subject / str(record.year)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / record.url.rsplit("/", 1)[-1]
    record.file = str(dest)

    sidecar = dest.with_suffix(dest.suffix + ".sha256")
    if dest.exists() and sidecar.exists() and not force:
        cached = sidecar.read_text(encoding="utf-8").split()[0].strip()
        actual = hashlib.sha256(dest.read_bytes()).hexdigest()
        if cached == actual:
            record.status = "cached"
            record.sha256 = actual
            record.bytes = dest.stat().st_size
            record.finished_at = now_iso()
            journal.write("skip", key=record.key, reason="sha256 matches cache", sha256=actual)
            return record
        journal.write("cache_mismatch", key=record.key, expected=cached, actual=actual)

    journal.write("download_start", key=record.key, url=record.url)
    for attempt in range(1, retries + 1):
        record.attempts = attempt
        try:
            started = time.time()
            with requests.get(
                record.url, headers={"User-Agent": UA}, timeout=timeout, stream=True
            ) as resp:
                record.http_status = resp.status_code
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                digest = hashlib.sha256()
                size = 0
                tmp = dest.with_suffix(dest.suffix + ".part")
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=262_144):
                        if chunk:
                            digest.update(chunk)
                            size += len(chunk)
                            fh.write(chunk)
                tmp.replace(dest)
            record.sha256 = digest.hexdigest()
            record.bytes = size
            record.status = "downloaded"
            record.error = None
            record.finished_at = now_iso()
            sidecar.write_text(f"{record.sha256}  {dest.name}\n", encoding="utf-8")
            journal.write(
                "download_done",
                key=record.key,
                bytes=size,
                sha256=record.sha256,
                seconds=round(time.time() - started, 1),
                attempt=attempt,
            )
            return record
        except Exception as exc:  # noqa: BLE001 - журналируем любую ошибку
            record.error = f"{type(exc).__name__}: {exc}"
            journal.write("download_error", key=record.key, attempt=attempt, error=record.error)
            if attempt < retries:
                time.sleep(min(2 ** attempt, 15))
    record.status = "failed"
    record.finished_at = now_iso()
    return record


def _zip_member_name(info: zipfile.ZipInfo) -> str:
    """Имя файла внутри архива: ФИПИ кладёт CP866 без UTF-8 флага.

    ``zipfile`` в этом случае декодирует байты как cp437, и русские имена
    превращаются в мусор. Пере-декодируем cp437 -> cp866 (при неудаче cp1251).
    """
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


def extract_pdfs(zip_path: Path, dest_dir: Path, journal: Journal, key: str) -> list[dict]:
    """Распаковывает PDF из архива, считает sha256 и число страниц."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if not _zip_member_name(info).lower().endswith(".pdf"):
                continue
            blob = zf.read(info)
            name = Path(_zip_member_name(info)).name
            (dest_dir / name).write_bytes(blob)
            entry: dict = {
                "name": name,
                "bytes": len(blob),
                "sha256": sha256_bytes(blob),
                "pages": None,
                "kind": None,
                "error": None,
            }
            try:
                reader = PdfReader(io.BytesIO(blob))
                entry["pages"] = len(reader.pages)
                head = (reader.pages[0].extract_text() or "")[:500].lower()
                if "кодификатор" in head:
                    entry["kind"] = "kodifikator"
                elif "спецификация" in head:
                    entry["kind"] = "specifikaciya"
                elif "демонстрационн" in head:
                    entry["kind"] = "demo"
            except Exception as exc:  # noqa: BLE001
                entry["error"] = f"{type(exc).__name__}: {exc}"
            entries.append(entry)
    journal.write("extract_done", key=key, pdfs=[e["name"] for e in entries])
    return entries


def _flatten(text: str) -> str:
    return re.sub(r"\s+", " ", text)


class PdfDoc:
    """Текст PDF с обратным отображением offset -> номер страницы."""

    def __init__(self, path: Path) -> None:
        reader = PdfReader(str(path))
        self.pages = [_flatten(page.extract_text() or "") for page in reader.pages]
        self._starts: list[int] = []
        position = 0
        for text in self.pages:
            self._starts.append(position)
            position += len(text) + 1
        self.text = " ".join(self.pages)

    def page_of(self, offset: int) -> int:
        index = bisect.bisect_right(self._starts, offset) - 1
        return max(index, 0) + 1



FACT_PATTERNS = {
    "total_tasks": r"включает в себя\s+(\d{1,2})\s+задани",
    "part1_tasks": r"Часть 1 содержит\s+(\d{1,2})\s+задани[йяе]*",
    "part2_tasks": r"Часть 2 содержит\s+(\d{1,2})\s+задани[йяе]*",
    "short_answer_tasks": r"(\d{1,2})\s+задани[йяе]*\s+с кратким ответом",
    "detailed_answer_tasks": r"(\d{1,2})\s+задани[йяе]*\s+с разв[её]рнутым ответом",
    "max_primary_score": r"максимальн\w+\s+первичн\w+\s+балл\w*[^\d]{0,60}(\d{1,3})",
}

CHANGES_RE = re.compile(
    r"Изменения в КИМ\s*(?:ЕГЭ\s*)?(\d{4})\s*(?:года|г\.)?\s*"
    r"(?:по\s+сравнению\s+с|в\s+сравнении\s+с)\s*(?:КИМ\s*)?(?:ЕГЭ\s*)?(\d{4})"
)

STOP_MARKERS = (
    "Структура варианта КИМ",
    "Обобщённый план",
    "Обобщенный план",
    "Продолжительность экзамена",
    "Дополнительные материалы",
    "Система оценивания",
)

PART2_START = "Часть 2 содержит"
PART2_END = "Таблица 1"
TASK_REF_RE = re.compile(r"Задани[ея]\s*(\d{1,2})(?:\s*[–—-]\s*(\d{1,2}))?")
AND_REF_RE = re.compile(r"Задани[ея]\s*(\d{1,2})\s*и\s*(\d{1,2})")
RANGE_RE = re.compile(r"(?<![\d])(\d{1,2})\s*[–—-]\s*(\d{1,2})\s*[–—]\s")
HYPHEN_BREAK_RE = re.compile(r"(\w)-\s+(\w)")

# type_id -> официальные формулировки спецификации (дословные), по которым
# задание относится к типу. Сопоставление формулировки с type_id взято из
# data/kb/history_task_types.json (name_ru/description_ru), а не придумано.
EXPLICIT_RULES = (
    ("cause_effect", ("устанавливать причинно-следственные связи",)),
    (
        "concept_and_fact",
        ("знания исторических понятий", "использовать соответствующие термины"),
    ),
    ("comparison", ("умение сравнивать",)),
    (
        "argumentation",
        (
            "формулировать аргументы",
            "аргументацию различных точек зрения",
            "аргументация различных точек зрения",
        ),
    ),
)


def extract_part2_map(
    spec: str, page_of: Optional[Callable[[int], int]] = None
) -> dict:
    """Номер задания части 2 -> type_id по официальной формулировке.

    Возвращает записи только там, где спецификация прямо называет проверяемое
    умение. Для остальных заданий (анализ источника/изображения, сочинение)
    type_id=None — в словаре KB нет соответствующего типа.
    """
    start = spec.find(PART2_START)
    if start < 0:
        return {}
    end = spec.find(PART2_END, start)
    region = spec[start : end if end > 0 else start + 4000]

    marks: dict[int, set[int]] = {}
    for match in TASK_REF_RE.finditer(region):
        first = int(match.group(1))
        last = int(match.group(2)) if match.group(2) else first
        marks.setdefault(match.start(), set()).update(range(first, last + 1))
    for match in AND_REF_RE.finditer(region):
        marks.setdefault(match.start(), set()).update(
            {int(match.group(1)), int(match.group(2))}
        )
    for match in RANGE_RE.finditer(region):
        first, last = int(match.group(1)), int(match.group(2))
        if last > first:
            marks.setdefault(match.start(), set()).update(range(first, last + 1))
    positions = sorted(marks)

    candidates: dict[int, list[tuple[Optional[str], str, int]]] = {}
    for idx, pos in enumerate(positions):
        stop = positions[idx + 1] if idx + 1 < len(positions) else min(len(region), pos + 420)
        segment = region[pos:stop].strip()
        normalized = HYPHEN_BREAK_RE.sub(r"\1-\2", segment)
        type_id: Optional[str] = None
        for candidate, phrases in EXPLICIT_RULES:
            if any(phrase in normalized for phrase in phrases):
                type_id = candidate
                break
        page = page_of(start + pos) if page_of else 0
        for number in sorted(marks[pos]):
            candidates.setdefault(number, []).append((type_id, segment[:420], page))

    result: dict[str, dict] = {}
    for number, found in sorted(candidates.items()):
        chosen = next((item for item in found if item[0]), found[0])
        result[str(number)] = {
            "type_id": chosen[0],
            "quote": chosen[1],
            "page": chosen[2],
        }
    return result



def extract_facts(year_dir: Path, record: YearRecord) -> dict:
    """Извлекает проверяемые факты из официальных PDF (спецификация/демоверсия)."""
    facts: dict = {
        "subject": record.subject,
        "year": record.year,
        "sha256": record.sha256,
        "facts": {},
        "changes": None,
        "part2_map": {},
        "demo_present": False,
        "inference_required": True,
        "notes": [],
    }
    by_kind = {
        e["kind"]: year_dir / "pdf" / e["name"] for e in record.pdfs if e.get("kind")
    }
    spec_path = by_kind.get("specifikaciya")
    demo_path = by_kind.get("demo")
    if not spec_path:
        facts["notes"].append("спецификация не найдена в архиве — факты не извлечены")
        return facts

    spec_doc = PdfDoc(spec_path)
    spec = spec_doc.text
    facts["spec_file"] = spec_path.name
    facts["spec_pages"] = len(spec_doc.pages)
    for name, pattern in FACT_PATTERNS.items():
        match = re.search(pattern, spec, re.I)
        if match:
            facts["facts"][name] = int(match.group(1))
            start = max(match.start() - 120, 0)
            facts["facts"][name + "_quote"] = spec[start : match.end() + 80].strip()
            facts["facts"][name + "_page"] = spec_doc.page_of(match.start())

    change = CHANGES_RE.search(spec)
    if change:
        tail = spec[change.end() : change.end() + 2500]
        cut = len(tail)
        for marker in STOP_MARKERS:
            pos = tail.find(marker)
            if pos > 40:
                cut = min(cut, pos)
        facts["changes"] = {
            "year": int(change.group(1)),
            "compared_with": int(change.group(2)),
            "quote": tail[:cut].strip(),
            "page": spec_doc.page_of(change.start()),
        }
    else:
        facts["notes"].append("раздел «Изменения в КИМ ...» в спецификации не найден")

    facts["part2_map"] = extract_part2_map(spec, spec_doc.page_of)
    facts["demo_present"] = demo_path is not None
    if not demo_path:
        facts["notes"].append("демоверсия не найдена в архиве")
    else:
        facts["demo_file"] = demo_path.name

    facts["notes"].append(
        "part2_map: type_id присвоен только там, где спецификация дословно "
        "называет проверяемое умение; формулировка приведена в quote. "
        "Сопоставление формулировки с type_id опирается на "
        "data/kb/history_task_types.json, поэтому inference_required=true."
    )
    return facts


def extract_all_pdfs(records: dict[str, YearRecord], out_dir: Path, journal: Journal) -> None:
    for key in sorted(records):
        record = records[key]
        if record.status not in ("downloaded", "cached") or not record.file:
            continue
        zip_path = Path(record.file)
        if not zip_path.exists():
            journal.write("extract_missing_zip", key=key, path=str(zip_path))
            continue
        try:
            record.pdfs = extract_pdfs(zip_path, zip_path.parent / "pdf", journal, key)
        except zipfile.BadZipFile as exc:
            record.error = f"BadZipFile: {exc}"
            journal.write("extract_error", key=key, error=record.error)


def resolve_urls(subject: str, years: list[int], timeout: int, journal: Journal) -> dict[int, tuple[str, str]]:
    """Возвращает {year: (url, source)}: сначала автообнаружение, затем fallback."""
    resolved: dict[int, tuple[str, str]] = {}
    try:
        discovered = discover_links(subject, timeout)
        journal.write("discovery_ok", subject=subject, years=sorted(discovered))
    except Exception as exc:  # noqa: BLE001
        discovered = {}
        journal.write("discovery_error", subject=subject, error=f"{type(exc).__name__}: {exc}")

    fallback = FALLBACK_URLS.get(subject, {})
    for year in years:
        if year in discovered:
            resolved[year] = (discovered[year], "discovered")
        elif year in fallback:
            resolved[year] = (fallback[year], "fallback")
        else:
            journal.write("url_missing", subject=subject, year=year)
    return resolved


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Скачивание архивов КИМ ФИПИ с журналированием и sha256."
    )
    parser.add_argument("--subject", default="history", choices=sorted(SUBJECT_ALIASES))
    parser.add_argument("--years", default="2015-2023", help="например 2015-2023 или 2015,2017")
    parser.add_argument("--out-dir", default="corpus_raw/kb_sources")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--force", action="store_true", help="перекачать даже при совпадении sha256")
    parser.add_argument("--dry-run", action="store_true", help="только показать план")
    parser.add_argument("--download-only", action="store_true", help="без распаковки и фактов")
    parser.add_argument("--facts-json", default=None, help="куда сохранить извлечённые факты")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    years = parse_years(args.years)
    out_dir = Path(args.out_dir)
    journal = Journal(out_dir / "downloads.jsonl")
    resolved = resolve_urls(args.subject, years, args.timeout, journal)

    records: dict[str, YearRecord] = {}
    for year in years:
        if year not in resolved:
            record = YearRecord(subject=args.subject, year=year, status="failed")
            record.error = "official URL not resolved"
            journal.write("url_unresolved", subject=args.subject, year=year)
            records[record.key] = record
            continue
        url, source = resolved[year]
        records[f"{args.subject}:{year}"] = YearRecord(
            subject=args.subject, year=year, url=url, url_source=source
        )

    print(f"subject={args.subject} years={years} out={out_dir} workers={args.workers}")
    for key, record in sorted(records.items()):
        print(f"  {key:>18}  [{record.url_source or 'none'}]  {record.url or '-'}")

    if args.dry_run:
        print("dry-run: ничего не скачано")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    pending = [r for r in records.values() if r.url]
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(
                download_year,
                record,
                out_dir,
                journal,
                timeout=args.timeout,
                retries=args.retries,
                force=args.force,
            ): record.key
            for record in pending
        }
        for future in as_completed(futures):
            key = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001
                records[key].status = "failed"
                records[key].error = f"{type(exc).__name__}: {exc}"
                journal.write("worker_error", key=key, error=records[key].error)
                continue
            records[key] = result
            print(f"  {key:>18}  {result.status:<10} {result.bytes or 0:>10} B")
            write_manifest(manifest_path, records)

    if not args.download_only:
        extract_all_pdfs(records, out_dir, journal)
        facts_out = Path(args.facts_json) if args.facts_json else out_dir / f"{args.subject}_facts.json"
        payload = []
        for key in sorted(records):
            record = records[key]
            if record.status not in ("downloaded", "cached") or not record.file:
                continue
            payload.append(extract_facts(Path(record.file).parent, record))
        facts_out.parent.mkdir(parents=True, exist_ok=True)
        facts_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"facts -> {facts_out} ({len(payload)} years)")

    write_manifest(manifest_path, records)
    failed = [k for k, r in records.items() if r.status == "failed"]
    print(f"manifest -> {manifest_path}")
    print(f"ok={len(records) - len(failed)} failed={len(failed)}" + (f" {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())




