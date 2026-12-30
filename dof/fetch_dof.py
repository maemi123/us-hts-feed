"""Daily mirror of Mexico DOF foreign-trade notices via the SIDOF API.

The server in China cannot resolve or reach dof.gob.mx, and DOF itself returns
HTTP 504 to the US-hosted GitHub runner.  SIDOF (sidof.segob.gob.mx), the
Secretaría de Gobernación's official DOF information system, is reachable from
the runner and exposes the same notes as JSON (table of contents + full HTML).

This script fetches the last few days' tables of contents, keeps notices from
the agencies that issue foreign-trade rules (SE, SHCP, SAT, ANAM) or whose
title is trade-related, stores each notice's plain text under dof/notices/,
and writes dof/latest.json as the feed consumed by clahor's data_watch.

Public data only; no credentials; no AI here (the clahor server runs the model
and writes its own DB).  Run by .github/workflows/dof-fetch.yml.
"""

from __future__ import annotations

import html
import json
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
USER_AGENT = "clahor-dof-feed/1.0 (+https://github.com/maemi123/us-hts-feed)"
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, */*;q=0.8",
}
MEXICO_TZ = timezone(timedelta(hours=-6))  # Mexico City has no DST since 2022
LOOKBACK_DAYS = 4
KEEP_DAYS = 14
TEXT_LIMIT = 300_000
NOTES_DIR = Path("dof/notices")
LATEST_PATH = Path("dof/latest.json")
AGENCY_HINTS = (
    "SECRETARIA DE ECONOMIA",
    "SECRETARIA DE HACIENDA Y CREDITO PUBLICO",
    "SERVICIO DE ADMINISTRACION TRIBUTARIA",
    "AGENCIA NACIONAL DE ADUANAS",
)
TRADE_TITLE = re.compile(
    r"arancel|importaci[oó]n|importar|exportaci[oó]n|exportar|aduan|"
    r"comercio exterior|fracci[oó]n(?:es)? arancelaria|TIGIE|LIGIE|\bNICO\b|"
    r"\bcupo|cuota compensatoria|PROSEC|IMMEX|regla\s*(?:8|octava)|"
    r"anexo\s*2\d|pedimento|valor\s+(?:en\s+)?aduana|"
    r"NOM-\d|normas oficiales mexicanas|reglas generales de comercio exterior|"
    r"impuestos generales de importaci[oó]n",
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


def get_json(path: str, *, timeout: int = 45, attempts: int = 4) -> dict[str, Any]:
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
        time.sleep(1.5 * attempt)
    raise RuntimeError(f"failed to fetch {url}: {error}")


def official_url(note_id: int, day: date) -> str:
    return (
        f"https://dof.gob.mx/nota_detalle.php?codigo={note_id}"
        f"&fecha={day.strftime('%d/%m/%Y')}"
    )


def note_matches(agency: str, title: str) -> bool:
    if any(hint in agency.upper() for hint in AGENCY_HINTS):
        return True
    return bool(TRADE_TITLE.search(title))


def load_existing() -> dict[str, dict[str, Any]]:
    items: dict[str, dict[str, Any]] = {}
    if not NOTES_DIR.exists():
        return items
    for path in NOTES_DIR.glob("*.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("id") and isinstance(doc.get("text"), str):
            items[str(doc["id"])] = doc
    return items


def save_note(record: dict[str, Any]) -> None:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    path = NOTES_DIR / f"{record['id']}.json"
    path.write_text(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


def fetch_note(note: dict[str, Any]) -> dict[str, Any]:
    payload = get_json(f"notas/nota/{note['id']}")
    nota = payload.get("Nota") or {}
    if not isinstance(nota, dict) or not nota:
        raise ValueError("Nota is empty")
    raw_html = str(nota.get("cadenaContenido") or "")
    text = html_to_text(raw_html)
    if not text.strip():
        raise ValueError("empty note text")
    truncated = len(text) > TEXT_LIMIT
    return {
        "id": int(note["id"]),
        "date": note["date"],
        "edition": note["edition"],
        "agency": note["agency"],
        "branch": note["branch"],
        "title": note["title"],
        "url": official_url(int(note["id"]), date.fromisoformat(note["date"])),
        "sidof_url": f"https://sidof.segob.gob.mx/notas/{note['id']}",
        "html_chars": len(raw_html),
        "text_chars": len(text),
        "truncated": truncated,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "text": text[:TEXT_LIMIT],
    }


def collect_day(day: date, existing: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (matched note stubs, errors) for one publication date."""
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
            if raw.get("tipoNota") == "AVISO" or raw.get("codOrgaUno") == "AV":
                continue
            agency = str(raw.get("codOrgaDos") or "").strip()
            if not note_matches(agency, title):
                continue
            codigo = raw.get("codNota")
            if not isinstance(codigo, (int, str)) or not str(codigo).isdigit():
                continue
            note_id = int(codigo)
            if str(note_id) in existing:
                stub = existing[str(note_id)]
                matched.append(
                    {
                        "id": note_id,
                        "date": stub.get("date") or day.isoformat(),
                        "edition": stub.get("edition") or edition,
                        "agency": agency,
                        "branch": str(raw.get("codOrgaUno") or ""),
                        "title": title,
                    }
                )
                continue
            stub = {
                "id": note_id,
                "date": day.isoformat(),
                "edition": edition,
                "agency": agency,
                "branch": str(raw.get("codOrgaUno") or ""),
                "title": title,
            }
            try:
                record = fetch_note(stub)
                save_note(record)
                existing[str(note_id)] = record
                matched.append(stub)
                time.sleep(0.35)
            except Exception as exc:  # noqa: BLE001
                errors.append({"id": note_id, "date": day.isoformat(), "error": f"{type(exc).__name__}: {exc}"})
    return matched, errors


def build_latest() -> dict[str, Any]:
    cutoff = (datetime.now(MEXICO_TZ).date() - timedelta(days=KEEP_DAYS)).isoformat()
    items: list[dict[str, Any]] = []
    for path in sorted(NOTES_DIR.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        day = str(doc.get("date") or "")
        if not day or day < cutoff:
            path.unlink(missing_ok=True)
            continue
        items.append(
            {
                "id": int(doc["id"]),
                "date": day,
                "edition": doc.get("edition"),
                "agency": doc.get("agency"),
                "branch": doc.get("branch"),
                "title": doc.get("title"),
                "url": doc.get("url"),
                "sidof_url": doc.get("sidof_url"),
                "text_file": f"dof/notices/{doc['id']}.json",
                "text_chars": doc.get("text_chars"),
                "truncated": bool(doc.get("truncated")),
                "fetched_at": doc.get("fetched_at"),
            }
        )
    items.sort(key=lambda x: (x["date"], x["id"]), reverse=True)
    return {
        "ok": True,
        "source": "SIDOF (sidof.segob.gob.mx)",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "count": len(items),
        "items": items,
    }


def main() -> int:
    today = datetime.now(MEXICO_TZ).date()
    existing = load_existing()
    days: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, Any]] = []
    ok_days = 0
    for offset in range(LOOKBACK_DAYS, -1, -1):
        day = today - timedelta(days=offset)
        try:
            matched, day_errors = collect_day(day, existing)
            ok_days += 1
            days[day.isoformat()] = {"matched": len(matched)}
            errors.extend(day_errors)
        except Exception as exc:  # noqa: BLE001
            days[day.isoformat()] = {"error": f"{type(exc).__name__}: {exc}"}
            errors.append({"date": day.isoformat(), "error": f"{type(exc).__name__}: {exc}"})
        time.sleep(0.5)
    if not ok_days:
        print(json.dumps({"ok": False, "days": days, "errors": errors}, ensure_ascii=False))
        return 1
    latest = build_latest()
    latest["days"] = days
    latest["errors"] = errors
    LATEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    LATEST_PATH.write_text(
        json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "ok": True,
                "items": latest["count"],
                "fetched_at": latest["fetched_at"],
                "days": days,
                "errors": errors,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
