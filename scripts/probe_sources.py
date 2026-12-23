#!/usr/bin/env python3
"""
ZeeTV Personal GitHub Source Auto-Probe & Updater
- Reads seed sources from sources.json (and optional upstream MoonTV/LunaTV/LibreTV JSON URLs)
- Concurrently probes every AppleCMS VOD API (`?ac=list`) and IPTV M3U playlist
- Drops dead/404/timeout sources, sorts working VOD sources by response latency
- Writes clean ZeeTV-compatible sources.json
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES_FILE = ROOT / "sources.json"
TIMEOUT_SEC = 8
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"

# Optional extra upstream JSON URLs (supports ZeeTV/LibreTV `sources` and MoonTV/LunaTV `api_site`)
UPSTREAM_VOD_JSON_URLS: list[str] = [
    # Example: "https://raw.githubusercontent.com/hafrey1/LunaTV-config/main/config.json",
]


def http_get(url: str, timeout: int = TIMEOUT_SEC) -> tuple[int, str, int]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(256 * 1024).decode("utf-8", errors="ignore")
        ms = int((time.monotonic() - t0) * 1000)
        return resp.status, data, ms


def load_upstream_vods(urls: list[str]) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    for u in urls:
        try:
            _, text, _ = http_get(u, timeout=10)
            obj = json.loads(text)
            if isinstance(obj, dict):
                for item in obj.get("sources", []) or []:
                    if isinstance(item, dict) and item.get("url"):
                        found.append({"name": str(item.get("name") or "点播源"), "url": str(item["url"]).strip().rstrip("/")})
                api_site = obj.get("api_site") or obj.get("api_sites") or {}
                if isinstance(api_site, dict):
                    for key, entry in api_site.items():
                        if isinstance(entry, dict) and entry.get("api"):
                            found.append({"name": str(entry.get("name") or key), "url": str(entry["api"]).strip().rstrip("/")})
        except Exception as exc:
            print(f"[WARN] upstream {u}: {exc}", file=sys.stderr)
    return found


def probe_vod(entry: dict[str, str]) -> tuple[bool, int, dict[str, str]]:
    base = entry["url"].strip().rstrip("/")
    sep = "&" if "?" in base else "?"
    test_url = f"{base}{sep}ac=list&pg=1"
    try:
        code, body, ms = http_get(test_url)
        if code != 200:
            return False, ms, entry
        parsed = json.loads(body)
        items = parsed.get("list") or []
        ok = isinstance(items, list) and len(items) > 0
        return ok, ms, {"name": entry["name"], "url": base}
    except Exception:
        return False, 99999, entry


def probe_live(entry: dict[str, str]) -> tuple[bool, int, dict[str, str]]:
    url = entry["url"].strip()
    try:
        code, body, ms = http_get(url)
        ok = code == 200 and ("#EXTM3U" in body or "#EXTINF" in body or ",http" in body)
        return ok, ms, {"name": entry["name"], "url": url}
    except Exception:
        return False, 99999, entry


def dedupe(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for item in items:
        u = item.get("url", "").strip().rstrip("/")
        if u and u not in seen:
            seen.add(u)
            out.append({"name": item.get("name", u).strip(), "url": u})
    return out


def main() -> int:
    data = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    vod_candidates = dedupe((data.get("sources") or []) + load_upstream_vods(UPSTREAM_VOD_JSON_URLS))
    live_candidates = dedupe(data.get("liveSources") or [])

    alive_vods: list[tuple[int, dict[str, str]]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for ok, ms, item in pool.map(probe_vod, vod_candidates):
            status = f"OK ({ms}ms)" if ok else "DEAD"
            print(f"[VOD] {status:<12} {item['name']} -> {item['url']}")
            if ok:
                alive_vods.append((ms, item))

    alive_lives: list[dict[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for ok, ms, item in pool.map(probe_live, live_candidates):
            status = f"OK ({ms}ms)" if ok else "DEAD"
            print(f"[LIVE] {status:<11} {item['name']} -> {item['url']}")
            if ok:
                alive_lives.append(item)

    alive_vods.sort(key=lambda pair: pair[0])
    # Safety guard: never wipe out the file if GitHub runner network blipped completely
    final_vods = [item for _, item in alive_vods] if alive_vods else data.get("sources", [])
    final_lives = alive_lives if alive_lives else data.get("liveSources", [])

    output = {
        "sources": final_vods,
        "liveSources": final_lives,
    }
    SOURCES_FILE.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Updated sources.json: {len(final_vods)} VOD, {len(final_lives)} Live")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
