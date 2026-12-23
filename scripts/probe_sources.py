#!/usr/bin/env python3
"""
ZeeTV Auto-Restock & Deep Health-Probe Updater
- Automatically pulls fresh VOD sources from actively maintained family-clean upstream configs
  (hafrey1/LunaTV-config jingjian, smallmain/moontv-aggr-config lite/full) + existing sources.json
- Strictly filters out adult/18+/NSFW sites (including 🔞 emoji & known adult domains)
- Deep-probes every AppleCMS VOD API:
    1) `?ac=list&pg=1` -> verifies HTTP 200, valid JSON, non-empty movie list & latency
    2) `?ac=detail&ids=<id>` -> verifies playable stream URLs exist
- Deduplicates both by domain and by brand name (keeping the fastest mirror per provider)
- Auto-restocks & probes domestic-CDN IPTV M3U playlists (`fastly.jsdelivr.net`)
- Writes clean ZeeTV-compatible sources.json
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES_FILE = ROOT / "sources.json"
TIMEOUT_SEC = 7
MAX_VOD_SOURCES = 20
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

# Actively maintained, non-18+ upstream VOD JSON configs (auto-restock pool)
UPSTREAM_VOD_JSON_URLS: list[str] = [
    "https://raw.githubusercontent.com/hafrey1/LunaTV-config/main/jingjian.json",
    "https://raw.githubusercontent.com/smallmain/moontv-aggr-config/main/lite.json",
    "https://raw.githubusercontent.com/smallmain/moontv-aggr-config/main/full.json",
]

# Curated domestic-CDN IPTV M3U playlists (auto-restock pool)
UPSTREAM_LIVE_SOURCES: list[dict[str, str]] = [
    {"name": "myIPTV 国内 IPv4", "url": "https://fastly.jsdelivr.net/gh/suxuang/myIPTV@main/ipv4.m3u"},
    {"name": "vbskycn IPv4 直播源", "url": "https://fastly.jsdelivr.net/gh/vbskycn/iptv@master/tv/iptv4.m3u"},
    {"name": "ChinaIPTV / HongKong", "url": "https://fastly.jsdelivr.net/gh/hujingguang/ChinaIPTV@main/HongKong.m3u8"},
    {"name": "YueChan 国内热门频道", "url": "https://fastly.jsdelivr.net/gh/YueChan/Live@main/IPTV.m3u"},
    {"name": "YanG 综合直播源", "url": "https://fastly.jsdelivr.net/gh/YanG-1989/m3u@main/Gather.m3u"},
]

# Strict NSFW / adult keyword & domain filter for family automotive use
BLOCKED_KEYWORDS = (
    "🔞", "av", "18+", "成人", "福利", "伦理", "色情", "色猫", "色播", "麻豆", "草榴",
    "羞羞", "蜜桃", "精东", "辣椒", "黄瓜", "香蕉", "萝莉", "丝袜", "抖阴", "黑料",
    "杏吧", "番号", "无码", "有码", "熟女", "人妻", "里番", "禁片", "森林", "小鸡",
    "乐播", "奥斯卡", "奶香", "玉兔", "鸡坤", "老色", "大奶", "桃花", "滴滴", "精品资源",
    "鲨鱼", "色南国", "幸资源", "淫", "色色", "porn", "xxx", "sex", "adult",
    "91md", "155zy", "155api", "hsck", "fhapi", "bwzy", "lbapi", "aosikazy", "jkunzy",
    "yutuzy", "naixxzy", "slapibf", "thzy", "didizy", "shayuapi", "didizyw", "xiaojizy",
    "heiliao", "jingpinx", "ddzy", "xrbsp", "siwazyw", "ckzy", "msnii", "lsbzy",
)

LEADING_DECOR_RE = re.compile(r"^[\W_]+", re.UNICODE)
TRAILING_DECOR_RE = re.compile(r"[\s\-_|·•ᴴ]+$", re.UNICODE)
RAW_IP_HOST_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?$")


def clean_source_name(raw_name: str, fallback: str) -> str:
    name = LEADING_DECOR_RE.sub("", raw_name.strip())
    name = TRAILING_DECOR_RE.sub("", name).strip()
    name = re.sub(r"\s+", " ", name)
    return name if len(name) >= 2 else fallback


def brand_key(name: str, url: str) -> str:
    """Normalizes mirror variants (e.g. 无尽资源 / 无尽资源1 / wujinapi无尽) to one brand key."""
    host = urllib.parse.urlparse(url).netloc.lower()
    for token in (
        "wujin", "hongniu", "zuid", "apibd", "tyys", "guangsu", "jinying", "jyzy",
        "ukuapi", "sdzy", "360zy", "iqiyi", "ffzy", "mdzy", "modu", "huya", "yaya",
        "niuniu", "okzyw", "dzzy", "subo", "yhzy", "hhzy", "hhzyapi", "wolong", "lzi", "lzcaiji",
    ):
        if token in host:
            if token in ("jinying", "jyzy"):
                return "jinying"
            if token in ("mdzy", "modu"):
                return "modu"
            if token in ("lzi", "lzcaiji"):
                return "liangzi"
            return token
    cleaned = re.sub(r"(?i)(资源站|采集接口|点播|影视|资源|无广\d*线|\s|\d|\(|\)|（|）)", "", name)
    return cleaned.lower() or host


def is_family_safe(name: str, url: str) -> bool:
    combined = f"{name} {url}".lower()
    for kw in BLOCKED_KEYWORDS:
        if kw in combined:
            return False
    return True


def is_clean_https_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        return False
    if not parsed.netloc or RAW_IP_HOST_RE.match(parsed.netloc):
        return False
    return True


def http_get(url: str, timeout: int = TIMEOUT_SEC, max_bytes: int = 384 * 1024) -> tuple[int, str, int]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes).decode("utf-8", errors="ignore")
        ms = int((time.monotonic() - t0) * 1000)
        return resp.status, data, ms


def load_upstream_vods(urls: list[str]) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    for u in urls:
        try:
            code, text, ms = http_get(u, timeout=10)
            if code != 200:
                continue
            obj = json.loads(text)
            count_before = len(found)
            if isinstance(obj, dict):
                for item in obj.get("sources", []) or []:
                    if isinstance(item, dict) and item.get("url"):
                        raw_name = str(item.get("name") or "")
                        raw_url = str(item["url"]).strip().rstrip("/")
                        if is_family_safe(raw_name, raw_url):
                            found.append({"name": clean_source_name(raw_name, "点播源"), "url": raw_url})
                for dict_key in ("api_site", "api_sites"):
                    api_site = obj.get(dict_key)
                    if isinstance(api_site, dict):
                        for key, entry in api_site.items():
                            if isinstance(entry, dict) and entry.get("api"):
                                raw_name = str(entry.get("name") or key)
                                raw_url = str(entry["api"]).strip().rstrip("/")
                                if is_family_safe(raw_name, raw_url):
                                    found.append({"name": clean_source_name(raw_name, str(key)), "url": raw_url})
                for site in obj.get("sites", []) or []:
                    if isinstance(site, dict):
                        api = str(site.get("api") or "").strip().rstrip("/")
                        raw_name = str(site.get("name") or "")
                        if "api.php/provide/vod" in api.lower() and is_family_safe(raw_name, api):
                            found.append({"name": clean_source_name(raw_name, "点播源"), "url": api})
            print(f"[UPSTREAM] OK ({ms}ms, +{len(found) - count_before} clean candidates) {u}")
        except Exception as exc:
            print(f"[UPSTREAM] WARN {u}: {exc}", file=sys.stderr)
    return found


def probe_vod(entry: dict[str, str]) -> tuple[bool, int, dict[str, str]]:
    base = entry["url"].strip().rstrip("/")
    if not is_clean_https_url(base) or not is_family_safe(entry["name"], base):
        return False, 99999, entry
    sep = "&" if "?" in base else "?"
    list_url = f"{base}{sep}ac=list&pg=1"
    try:
        code, body, ms = http_get(list_url)
        if code != 200 or ms > 4500:
            return False, ms, entry
        parsed = json.loads(body)
        items = parsed.get("list") or []
        if not isinstance(items, list) or len(items) == 0:
            return False, ms, entry

        sample_meta = " ".join(
            f"{x.get('type_name', '')} {x.get('vod_name', '')}"
            for x in items[:6]
            if isinstance(x, dict)
        )
        if not is_family_safe(sample_meta, ""):
            return False, ms, entry

        # Deep probe: confirm detail endpoint returns real playable streams
        first_id = items[0].get("vod_id") if isinstance(items[0], dict) else None
        if first_id is not None:
            detail_url = f"{base}{sep}ac=detail&ids={urllib.parse.quote(str(first_id))}"
            d_code, d_body, d_ms = http_get(detail_url)
            if d_code != 200:
                return False, ms + d_ms, entry
            d_parsed = json.loads(d_body)
            d_list = d_parsed.get("list") or []
            if not d_list or not isinstance(d_list[0], dict):
                return False, ms + d_ms, entry
            play_url = str(d_list[0].get("vod_play_url") or "")
            if "http" not in play_url.lower():
                return False, ms + d_ms, entry
            return True, (ms + d_ms) // 2, {"name": entry["name"], "url": base}

        return True, ms, {"name": entry["name"], "url": base}
    except Exception:
        return False, 99999, entry


def probe_live(entry: dict[str, str]) -> tuple[bool, int, dict[str, str]]:
    url = entry["url"].strip()
    try:
        code, body, ms = http_get(url)
        ch_count = body.count("#EXTINF") + body.count(",http")
        ok = code == 200 and ("#EXTM3U" in body or "#EXTINF" in body or ",http" in body) and ch_count >= 10
        return ok, ms, {"name": entry["name"], "url": url}
    except Exception:
        return False, 99999, entry


def dedupe_candidates(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen_urls: set[str] = set()
    out: list[dict[str, str]] = []
    for item in items:
        u = item.get("url", "").strip().rstrip("/")
        name = clean_source_name(item.get("name", ""), u)
        if not is_clean_https_url(u) or not is_family_safe(name, u):
            continue
        key = u.lower()
        if key not in seen_urls:
            seen_urls.add(key)
            out.append({"name": name, "url": u})
    return out


def dedupe_lives(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for item in items:
        u = item.get("url", "").strip()
        if u and u not in seen:
            seen.add(u)
            out.append({"name": item.get("name", u).strip(), "url": u})
    return out


def main() -> int:
    data = json.loads(SOURCES_FILE.read_text(encoding="utf-8")) if SOURCES_FILE.exists() else {}
    existing_vods = data.get("sources") or []
    existing_lives = data.get("liveSources") or []

    upstream_vods = load_upstream_vods(UPSTREAM_VOD_JSON_URLS)
    vod_candidates = dedupe_candidates(existing_vods + upstream_vods)
    live_candidates = dedupe_lives(existing_lives + UPSTREAM_LIVE_SOURCES)

    print(f"Probing {len(vod_candidates)} unique clean HTTPS VOD candidates and {len(live_candidates)} Live candidates...")

    alive_vods: list[tuple[int, dict[str, str]]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        for ok, ms, item in pool.map(probe_vod, vod_candidates):
            if ok:
                print(f"[VOD]  OK ({ms}ms)   {item['name']} -> {item['url']}")
                alive_vods.append((ms, item))

    alive_lives: list[tuple[int, dict[str, str]]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for ok, ms, item in pool.map(probe_live, live_candidates):
            if ok:
                print(f"[LIVE] OK ({ms}ms)   {item['name']} -> {item['url']}")
                alive_lives.append((ms, item))

    alive_vods.sort(key=lambda pair: pair[0])
    alive_lives.sort(key=lambda pair: pair[0])

    # Keep only the fastest mirror per brand so every slot is a distinct VOD catalog
    seen_brands: set[str] = set()
    distinct_vods: list[dict[str, str]] = []
    for _, item in alive_vods:
        bk = brand_key(item["name"], item["url"])
        if bk not in seen_brands:
            seen_brands.add(bk)
            distinct_vods.append(item)
            if len(distinct_vods) >= MAX_VOD_SOURCES:
                break

    final_vods = distinct_vods if distinct_vods else existing_vods
    final_lives = [item for _, item in alive_lives] if alive_lives else existing_lives

    output = {
        "sources": final_vods,
        "liveSources": final_lives,
    }
    SOURCES_FILE.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Updated sources.json: {len(final_vods)} distinct clean VOD, {len(final_lives)} Live")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
