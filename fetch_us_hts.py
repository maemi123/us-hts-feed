#!/usr/bin/env python3
"""Fetch the current USITC HTS release metadata and official export.

Runs on a US GitHub Actions runner: hts.usitc.gov (Akamai) answers the company
server in China with HTTP 403/503, but accepts a plain non-browser User-Agent
from a US runner (Python-urllib / curl / CLAHOR-data-intake all get 200; a
browser UA gets 403).  Only public USITC data is downloaded here.

Outputs:
  latest.json  -- heartbeat + current release metadata (+ file hashes when a
                  release has been downloaded); committed to main daily.
  work/hts-export.json, work/ch99.pdf, work/meta.json -- only when the release
                  name changes; the workflow publishes them as a single
                  commit on the orphan ``data`` branch (force-pushed so the
                  repository does not grow by 27 MB per revision).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

UA = "Python-urllib/3.12"
CURRENT_RELEASE_URL = "https://hts.usitc.gov/reststop/currentRelease"
RELEASE_LIST_URL = "https://hts.usitc.gov/reststop/releaseList"
EXPORT_URL = (
    "https://hts.usitc.gov/reststop/exportList"
    "?from=0101&to=9999&format=JSON&styles=false"
)
CHAPTER99_URL = (
    "https://hts.usitc.gov/reststop/file"
    "?release=currentRelease&filename=Chapter%2099"
)
FEED_RAW_BASE = os.environ.get(
    "FEED_RAW_BASE", "https://raw.githubusercontent.com/maemi123/us-hts-feed"
).rstrip("/")
ROOT = Path(__file__).resolve().parent
WORK = ROOT / "work"
LATEST = ROOT / "latest.json"
RELEASE_RE = re.compile(r"^\d{4}HTSRev\d+$")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message: str) -> None:
    print(f"[{utc_now()}] {message}", flush=True)


def open_url(url: str, *, timeout: int = 180, attempts: int = 3):
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": UA,
                    "Accept": "*/*",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            return urllib.request.urlopen(request, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - retried, then raised
            last = exc
            log(f"request failed ({attempt}/{attempts}) {url}: {type(exc).__name__}: {exc}")
            if attempt < attempts:
                time.sleep(3 * attempt)
    raise RuntimeError(f"request failed after {attempts} attempts: {url}: {last}")


def get_json(url: str):
    with open_url(url, timeout=60) as response:
        body = response.read(4 * 1024 * 1024)
    return json.loads(body.decode("utf-8"))


def download(url: str, dest: Path, *, max_bytes: int = 128 * 1024 * 1024) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    total = 0
    with open_url(url) as response, tmp.open("wb") as stream:
        while True:
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                tmp.unlink(missing_ok=True)
                raise ValueError(f"download exceeds {max_bytes} bytes: {url}")
            digest.update(chunk)
            stream.write(chunk)
    tmp.replace(dest)
    return {"bytes": total, "sha256": digest.hexdigest()}


def fetch_metadata() -> tuple[dict, int]:
    current = get_json(CURRENT_RELEASE_URL)
    if not isinstance(current, dict):
        raise ValueError(f"unexpected currentRelease payload: {current!r}")
    name = str(current.get("name") or "").strip()
    if not RELEASE_RE.match(name):
        raise ValueError(f"unexpected currentRelease name: {name!r}")
    releases = get_json(RELEASE_LIST_URL)
    if not isinstance(releases, list) or not releases:
        raise ValueError("releaseList did not return a non-empty list")
    match = next(
        (item for item in releases if isinstance(item, dict) and item.get("name") == name),
        None,
    )
    published = None
    release_time = None
    title = str(current.get("title") or "").strip() or None
    description = str(current.get("description") or name).strip()
    if match:
        title = str(match.get("title") or title or "").strip() or None
        description = str(match.get("description") or description).strip()
        printed = str(match.get("date") or "").strip()
        if printed:
            published = datetime.strptime(printed, "%m/%d/%Y").strftime("%Y-%m-%d")
        release_time = str(match.get("time") or "").strip() or None
    return (
        {
            "name": name,
            "description": description,
            "title": title,
            "published": published,
            "release_time": release_time,
        },
        len(releases),
    )


def validate_export(path: Path) -> int:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or len(rows) < 20000:
        raise ValueError(f"exportList returned an unexpected row count: {len(rows) if isinstance(rows, list) else type(rows)}")
    if not rows or not {"htsno", "description", "general", "special", "other"} <= set(rows[0]):
        raise ValueError("exportList rows are missing expected HTS fields")
    return len(rows)


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    previous: dict = {}
    if LATEST.exists():
        try:
            previous = json.loads(LATEST.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}

    release, release_count = fetch_metadata()
    name = release["name"]
    log(f"current release: {name} ({release.get('published')})")

    previous_release = (previous.get("release") or {}).get("name")
    previous_files = previous.get("files") or {}
    need_download = not (
        previous_release == name
        and (previous_files.get("export") or {}).get("sha256")
        and (previous_files.get("chapter99") or {}).get("sha256")
    )

    files = previous_files
    if need_download:
        log("release changed or files missing: downloading exportList and Chapter 99 PDF")
        export_path = WORK / "hts-export.json"
        export_info = download(EXPORT_URL, export_path)
        rows = validate_export(export_path)
        export_info["rows"] = rows
        log(f"exportList ok: {export_info['bytes']} bytes, {rows} rows, sha256 {export_info['sha256'][:12]}")

        ch99_path = WORK / "ch99.pdf"
        ch99_info = download(CHAPTER99_URL, ch99_path)
        with ch99_path.open("rb") as stream:
            magic = stream.read(5)
        if magic != b"%PDF-":
            raise ValueError(f"Chapter 99 download is not a PDF (magic={magic!r})")
        if ch99_info["bytes"] < 5_000_000:
            raise ValueError(f"Chapter 99 PDF is suspiciously small: {ch99_info['bytes']} bytes")
        log(f"chapter99 ok: {ch99_info['bytes']} bytes, sha256 {ch99_info['sha256'][:12]}")

        files = {
            "export": {
                "path": "hts-export.json",
                "url": f"{FEED_RAW_BASE}/data/hts-export.json",
                "bytes": export_info["bytes"],
                "rows": rows,
                "sha256": export_info["sha256"],
                "release": name,
            },
            "chapter99": {
                "path": "ch99.pdf",
                "url": f"{FEED_RAW_BASE}/data/ch99.pdf",
                "bytes": ch99_info["bytes"],
                "sha256": ch99_info["sha256"],
                "release": name,
            },
        }
        meta_doc = {"release": release, "files": files, "built_at": utc_now()}
        (WORK / "meta.json").write_text(
            json.dumps(meta_doc, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    latest = {
        "checked_at": utc_now(),
        "ok": True,
        "release": release,
        "files": files,
        "source_urls": {
            "currentRelease": CURRENT_RELEASE_URL,
            "releaseList": RELEASE_LIST_URL,
            "exportList": EXPORT_URL,
            "chapter99": CHAPTER99_URL,
        },
        "release_count": release_count,
        "downloaded": bool(need_download),
        "previous_release": previous_release if need_download else previous.get("previous_release"),
    }
    LATEST.write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (WORK / "publish.json").write_text(
        json.dumps(
            {
                "need_publish": bool(need_download),
                "release": name,
                "published": release.get("published"),
            }
        ),
        encoding="utf-8",
    )

    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"need_publish={'true' if need_download else 'false'}\n")
            stream.write(f"release={name}\n")
    print(json.dumps(latest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
