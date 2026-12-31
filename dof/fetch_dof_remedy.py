"""Mirror Mexico's trade-remedy (antidumping / cuotas compensatorias) notices.

The clahor server in China cannot reach dof.gob.mx, and DOF answers 504 to the
GitHub runner too.  SIDOF (sidof.segob.gob.mx) is the Secretaría de Gobernación's
official DOF information system and answers the runner with JSON: one table of
contents per publication day plus each note's full HTML.

This script walks the SIDOF day index and keeps only notes published by the
Secretaría de Economía (SE) whose title mentions trade-remedy terms:
antidumping, cuotas compensatorias, discriminación de precios, prácticas
desleales, subvenciones, examen de vigencia, compromisos de precio, dumping.
Each kept note is stored as plain text in ``dof/remedy/<id>.json`` and listed in
``dof/remedy.json`` (metadata only).  Unlike ``dof/latest.json`` (a 14-day
rolling feed for the AI triage of new trade rules), remedy notices are never
deleted: an investigation runs for 1–2 years and older notices (initiation,
preliminary, extensions) are needed to explain the current stage.

First run backfills from INITIAL_FROM (2025-01-01); later runs scan from a few
days before the newest mirrored notice (or from any gap left by errors).  Public
data only; no credentials; no AI here.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

BASE_URL = "https://sidof.segob.gob.mx/dof/sidof"
USER_AGENT = "clahor-dof-remedy/1.0 (+https://github.com/maemi123/us-hts-feed)"
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, */*;q=0.8",
}
MEXICO_TZ = timezone(timedelta(hours=-6))  # Mexico City has no DST since 2022
INITIAL_FROM = date(2025, 1, 1)
LOOKBACK_DAYS = 7
#: v1 cut the text at 160 000 chars, which dropped the operative RESUELVE
#: section of 53 long resolutions (initiation / preliminary / final).  v2 keeps
#: the whole note; records written by v1 that were truncated are re-fetched.
EXTRACT_VERSION = 2
TEXT_LIMIT = 900_000
MAX_ERRORS_KEPT = 40
NOTES_DIR = Path("dof/remedy")
INDEX_PATH = Path("dof/remedy.json")
AGENCY_HINT = "ECONOMIA"
REMEDY_TITLE = re.compile(
    r"antidumping|anti-dumping|cuotas?\s+compensatorias?|"
    r"discriminaci[oó]n\s+de\s+precios|pr[aá]cticas\s+desleales|"
    r"examen\s+de\s+vigencia|subvenciones?|dumping|"
    r"compromisos?\s+de\s+precio|revisi[oó]n\s+de\s+la\s+cuota",
    re.I,
)
RETRY_STATUS = {429, 500, 502, 503, 504}
EDITIONS = (
    ("NotasMatutinas", "matutina"),
    ("NotasVespertinas", "vespertina"),
    ("NotasExtraordinarias", "extraordinaria"),
)


class _TextExtractor(HTMLParser):
    """HTML -> plain text, keeping block and cell boundaries readable."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table"}:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1
        elif tag in {"p", "div", "tr", "li", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        raw = html.unescape("".join(self.parts))
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(raw: str) -> str:
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    return parser.text()


def sidof_date(day: date) -> str:
    return day.strftime("%d-%m-%Y")


def get_json(path: str, *, timeout: int = 40, attempts: int = 2) -> dict[str, Any]:
    url = f"{BASE_URL}/{path.lstrip('/')}"
    error = "unknown"
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            if not isinstance(payload, dict):
                raise ValueError("response is not a JSON object")
            return payload
        except urllib.error.HTTPError as exc:
            error = f"HTTP {exc.code}"
            if exc.code not in RETRY_STATUS or attempt >= attempts:
                raise
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            if attempt >= attempts:
                raise
        time.sleep(1.2 * attempt)
    raise RuntimeError(f"failed to fetch {url}: {error}")


def official_url(note_id: int, day: date) -> str:
    return (
        f"https://dof.gob.mx/nota_detalle.php?codigo={note_id}"
        f"&fecha={day.strftime('%d/%m/%Y')}"
    )


def _is_current(doc: dict[str, Any]) -> bool:
    """A record is reusable when written by this extractor or never truncated."""
    if doc.get("extract_version") == EXTRACT_VERSION:
        return True
    return not doc.get("truncated")


def load_existing() -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    items: dict[str, dict[str, Any]] = {}
    stale: list[dict[str, Any]] = []
    if not NOTES_DIR.exists():
        return items, stale
    for path in NOTES_DIR.glob("*.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not (isinstance(doc, dict) and doc.get("id") and isinstance(doc.get("text"), str)):
            continue
        if _is_current(doc):
            items[str(doc["id"])] = doc
        else:
            stale.append(doc)
    return items, stale


def save_note(record: dict[str, Any]) -> None:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    path = NOTES_DIR / f"{record['id']}.json"
    path.write_text(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def fetch_note(stub: dict[str, Any]) -> dict[str, Any]:
    payload = get_json(f"notas/nota/{stub['id']}", attempts=3)
    nota = payload.get("Nota") or {}
    if not isinstance(nota, dict) or not nota:
        raise ValueError("Nota is empty")
    raw_html = str(nota.get("cadenaContenido") or "")
    text = html_to_text(raw_html)
    if not text.strip():
        raise ValueError("empty note text")
    truncated = len(text) > TEXT_LIMIT
    day = date.fromisoformat(stub["date"])
    return {
        "id": int(stub["id"]),
        "date": stub["date"],
        "edition": stub["edition"],
        "agency": stub["agency"],
        "branch": stub["branch"],
        "title": stub["title"],
        "url": official_url(int(stub["id"]), day),
        "sidof_url": f"https://sidof.segob.gob.mx/notas/{stub['id']}",
        "text_chars": len(text),
        "truncated": truncated,
        "extract_version": EXTRACT_VERSION,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "text": text[:TEXT_LIMIT],
    }


def collect_day(
    day: date, existing: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    payload = get_json(f"notas/{sidof_date(day)}")
    matched: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for group, edition in EDITIONS:
        rows = payload.get(group) or []
        if not isinstance(rows, list):
            continue
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            title = " ".join(str(raw.get("titulo") or "").split())
            if not title:
                continue  # agency separator row
            agency = str(raw.get("codOrgaDos") or "").strip()
            if AGENCY_HINT not in agency.upper():
                continue
            if not REMEDY_TITLE.search(title):
                continue
            codigo = raw.get("codNota")
            if not isinstance(codigo, (int, str)) or not str(codigo).isdigit():
                continue
            note_id = int(codigo)
            stub = {
                "id": note_id,
                "date": day.isoformat(),
                "edition": edition,
                "agency": agency,
                "branch": str(raw.get("codOrgaUno") or ""),
                "title": title,
            }
            if str(note_id) in existing:
                matched.append(stub)
                continue
            try:
                record = fetch_note(stub)
                save_note(record)
                existing[str(note_id)] = record
                matched.append(stub)
                time.sleep(0.25)
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {
                        "id": note_id,
                        "date": day.isoformat(),
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    return matched, errors


def build_index(
    *, run_from: date, run_to: date, scanned: int, new_notes: int, errors: list[dict[str, Any]]
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for path in sorted(NOTES_DIR.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or not doc.get("id"):
            continue
        items.append(
            {
                "id": int(doc["id"]),
                "date": str(doc.get("date") or ""),
                "edition": doc.get("edition"),
                "agency": doc.get("agency"),
                "branch": doc.get("branch"),
                "title": doc.get("title"),
                "url": doc.get("url"),
                "sidof_url": doc.get("sidof_url"),
                "text_file": f"dof/remedy/{doc['id']}.json",
                "text_chars": doc.get("text_chars"),
                "truncated": bool(doc.get("truncated")),
                "fetched_at": doc.get("fetched_at"),
            }
        )
    items.sort(key=lambda item: (item["date"], item["id"]), reverse=True)
    error_days = sorted({str(err.get("date") or "") for err in errors if err.get("date")})
    return {
        "ok": True,
        "source": "SIDOF (sidof.segob.gob.mx)",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(items),
        "last_run": {
            "from": run_from.isoformat(),
            "to": run_to.isoformat(),
            "scanned_days": scanned,
            "new_notes": new_notes,
            "errors": errors[:MAX_ERRORS_KEPT],
            # next run restarts from the oldest day that failed so a gap heals
            "gap_from": error_days[0] if error_days else None,
        },
        "items": items,
    }


def resolve_range(existing: dict[str, dict[str, Any]], today: date) -> tuple[date, date]:
    env_from = os.environ.get("REMEDY_FROM", "").strip()
    env_to = os.environ.get("REMEDY_TO", "").strip()
    end = date.fromisoformat(env_to) if env_to else today
    if env_from:
        return date.fromisoformat(env_from), end
    if not existing:
        return INITIAL_FROM, end
    latest = max(date.fromisoformat(str(doc.get("date"))) for doc in existing.values())
    start = min(latest - timedelta(days=3), today - timedelta(days=LOOKBACK_DAYS))
    hint_from = None
    if INDEX_PATH.exists():
        try:
            hint = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
            hint_from = (hint.get("last_run") or {}).get("gap_from")
        except (OSError, ValueError):
            hint_from = None
    if hint_from:
        try:
            hinted = date.fromisoformat(str(hint_from))
        except ValueError:
            hinted = None
        # only heal a recent gap; a chronically failing old day must not make
        # every daily run re-scan two years of history
        if hinted is not None and hinted >= today - timedelta(days=60):
            start = min(start, hinted)
    return max(start, INITIAL_FROM), end


def refresh_stale(stale: list[dict[str, Any]], existing: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Re-fetch notes saved by an older extractor (v1 truncated the tail)."""
    errors: list[dict[str, Any]] = []
    for doc in stale:
        stub = {
            "id": int(doc["id"]),
            "date": str(doc.get("date") or ""),
            "edition": doc.get("edition"),
            "agency": doc.get("agency"),
            "branch": doc.get("branch"),
            "title": doc.get("title"),
        }
        try:
            record = fetch_note(stub)
            save_note(record)
            existing[str(stub["id"])] = record
            time.sleep(0.25)
        except Exception as exc:  # noqa: BLE001
            errors.append(
                {
                    "id": stub["id"],
                    "date": stub["date"],
                    "error": f"refresh: {type(exc).__name__}: {exc}",
                }
            )
    return errors


def main() -> int:
    today = datetime.now(MEXICO_TZ).date()
    existing, stale = load_existing()
    before_refresh = len(existing)
    errors: list[dict[str, Any]] = refresh_stale(stale, existing)
    refreshed = len(existing) - before_refresh
    run_from, run_to = resolve_range(existing, today)
    days: dict[str, dict[str, Any]] = {}
    scanned = ok_days = new_notes = 0
    fail_streak = 0
    day = run_from
    while day <= run_to:
        scanned += 1
        try:
            before = len(existing)
            matched, day_errors = collect_day(day, existing)
            ok_days += 1
            fail_streak = 0
            new_notes += len(existing) - before
            days[day.isoformat()] = {"matched": len(matched)}
            errors.extend(day_errors)
        except Exception as exc:  # noqa: BLE001
            fail_streak += 1
            message = f"{type(exc).__name__}: {exc}"
            days[day.isoformat()] = {"error": message}
            errors.append({"date": day.isoformat(), "error": message})
            if fail_streak >= 15 and ok_days == 0:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "aborted_after": day.isoformat(),
                            "errors": errors[:5],
                        },
                        ensure_ascii=False,
                    )
                )
                return 1
        day += timedelta(days=1)
        time.sleep(0.3)
    if ok_days == 0:
        print(json.dumps({"ok": False, "days": scanned, "errors": errors[:5]}, ensure_ascii=False))
        return 1
    index = build_index(
        run_from=run_from, run_to=run_to, scanned=ok_days, new_notes=new_notes, errors=errors
    )
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "ok": True,
                "from": run_from.isoformat(),
                "to": run_to.isoformat(),
                "scanned_days": ok_days,
                "count": index["count"],
                "new_notes": new_notes,
                "refreshed": refreshed,
                "errors": len(errors),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
