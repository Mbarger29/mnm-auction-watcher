"""
Reference prices from MnMdb (https://mnm-db.com), the community market site.

MnMdb reads the Trem auction channel off the LiveMNM stream around the clock and
publishes every listing as auctions.json. This module downloads that file, caches
it, and boils it down to per-item averages the app can compare your own server's
prices against. The averaging follows MnMdb's own method: asking prices (WTS) per
single item, misreads trimmed, averaged over the last 10 days.

Data from the open-source mnm-tools project (MIT License), see LICENSE-mnm-tools.txt.
"""

import json
import os
import statistics
import time
import urllib.request
from datetime import datetime, timezone

SOURCES = [
    "https://mnm-db.com/auctions.json",
    "https://raw.githubusercontent.com/Boisteroux/mnm-tools/main/mnmdb/auctions.json",
]
SERVER = "Trem"            # the only market MnMdb records
MAX_AGE_HOURS = 6          # MnMdb republishes about every 6 hours


def _ts(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def trim_outliers(values):
    """Drop misread prices with an IQR fence (same idea MnMdb uses)."""
    v = sorted(values)
    if len(v) < 4:
        return v
    q = statistics.quantiles(v, n=4)
    iqr = q[2] - q[0]
    lo, hi = q[0] - 1.5 * iqr, q[2] + 1.5 * iqr
    kept = [x for x in v if lo <= x <= hi]
    return kept or v


def download(cache_path, timeout=60):
    """Fetch auctions.json, save it to cache_path. Returns the parsed data. Raises on failure."""
    last_err = None
    for url in SOURCES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "MnM-Auction-Watcher (personal use)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            data = json.loads(raw)
            if not isinstance(data, dict) or "listings" not in data:
                raise ValueError("unexpected file format")
            tmp = cache_path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(raw)
            os.replace(tmp, cache_path)
            return data
        except Exception as e:  # try the next source
            last_err = e
    raise RuntimeError(f"Couldn't download MnMdb prices ({last_err})")


def load_cache(cache_path):
    try:
        with open(cache_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def cache_age_hours(cache_path):
    try:
        return (time.time() - os.path.getmtime(cache_path)) / 3600
    except OSError:
        return None


def _side_stats(posts, now):
    """posts: list of (timestamp, unit_price). -> averages like MnMdb's item pages."""
    def within(days):
        return [p for t, p in posts if t >= now - days * 86400]
    p10, p30 = trim_outliers(within(10)), trim_outliers(within(30))
    return {
        "avg10": statistics.mean(p10) if p10 else None, "n10": len(p10),
        "median30": statistics.median(p30) if p30 else None, "n30": len(p30),
        "low30": min(p30) if p30 else None, "high30": max(p30) if p30 else None,
    }


def build_stats(data, now=None):
    """auctions.json -> {lowercase item name: {name, stack, sell:{...}, buy:{...}, last}}."""
    now = now or time.time()
    stacks = {k.lower(): v for k, v in (data.get("stacks") or {}).items()}
    raw = {}
    for l in data.get("listings") or []:
        if l.get("server", SERVER) != SERVER or l.get("intent") not in ("sell", "buy"):
            continue
        unit, name, t = l.get("unit"), l.get("item"), _ts(l.get("seen"))
        if not unit or not name or t is None:
            continue
        key = name.lower()
        r = raw.setdefault(key, {"name": name, "sell": [], "buy": [], "last": 0})
        r[l["intent"]].append((t, unit))
        r["last"] = max(r["last"], t)
        if l.get("perStack") and l.get("stack"):
            stacks.setdefault(key, l["stack"])
    out = {}
    for key, r in raw.items():
        out[key] = {"name": r["name"], "stack": stacks.get(key), "last": r["last"],
                    "sell": _side_stats(r["sell"], now), "buy": _side_stats(r["buy"], now)}
    return out


def generated_at(data):
    return _ts((data or {}).get("generatedAt"))
