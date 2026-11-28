"""
Auction line parser for Monsters & Memories /auction chat.

Turns OCR'd chat text like
    Bob auctions, "WTS [Copper Ore] x20 4s, [Wood] 5s stack"
into structured listings (player, intent, item, price in copper, stack/qty flags).

Ported to Python from the parser in mnm-tools (MIT License, (c) 2026 Zak "threefires"),
https://github.com/Boisteroux/mnm-tools - see LICENSE-mnm-tools.txt.
"""

import os
import re

# 1 plat = 100 gold = 10,000 silver = 1,000,000 copper
COINS = {
    "p": 1_000_000, "pp": 1_000_000, "plat": 1_000_000, "platinum": 1_000_000,
    "g": 10_000, "gp": 10_000, "gold": 10_000,
    "s": 100, "sp": 100, "silver": 100,
    "c": 1, "cp": 1, "copper": 1,
}
INTENTS = {
    "wts": "sell", "wtb": "buy", "wtt": "trade", "selling": "sell", "buying": "buy",
    "iso": "buy", "pc": "inquiry", "price check": "inquiry",
}
QUALIFIERS = {"pst", "pm", "tell", "obo", "ono", "ea", "each", "stack", "stacks", "stk",
              "or", "best", "offer", "for", "a", "per", "and", "the", "cheap", "lf", "me"}
ABBREVIATIONS = {"bcm": "Brilliant Crystallized Magic"}

# "20 copper ore" / "5 gold bars" are items, not coins: full metal words followed by an
# item-ish noun are skipped.
_METAL_ITEM = r"(?!\s+(?:ore|bars?|scraps?|plates?|chains?|links?|wire|ring|earring|necklace|bracelet|dust|nuggets?|ingots?|fasteners?|rivets?|sheets?)\b)"
COIN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:(platinum|gold|silver|copper)" + _METAL_ITEM +
                     r"|(plat|pp|p|gp|g|sp|s|cp|c))\b", re.I)
SPEAKER_RE = re.compile(r"^\S+\s+(?:auctions|says|tells|shouts|yells|whispers|emotes)\b", re.I)
LINE_RE = re.compile(r"^(\S+)\s+auctions?\s*[,.]?\s*[\"“”']?(.*?)[\"“”']?\s*$", re.I)
INTENT_RE = re.compile(r"^[\s\\/.|]*(w[\s.]*t[\s.]*[sbt]\b|selling\b|buying\b|iso\b|pc\b|price\s*check\b)[:,]?\s*", re.I)
BRACKET_RE = re.compile(r"[\[\(\{]([^\]\)\}\[]+)[\]\)\}]")


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()


def load_items(path=None):
    """Item names (normalized -> display name) so un-bracketed mentions can be recognised."""
    import json
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "items.json")
    try:
        with open(path, encoding="utf-8") as f:
            return {norm(name): name for name in json.load(f)}
    except (OSError, ValueError):
        return {}


def parse_coins(text):
    """Sum every coin amount in a string -> copper. '1g 5s' -> 10500. None if no coins."""
    total, found = 0.0, False
    for m in COIN_RE.finditer(text):
        mult = COINS.get((m.group(2) or m.group(3)).lower())
        if mult is None:
            continue
        total += float(m.group(1)) * mult
        found = True
    return round(total) if found else None


def parse_qty(text):
    qty = None
    m = re.search(r"(?:\bx\s*(\d+))|(?:\b(\d+)\s*x\b)", text, re.I)
    if m:
        qty = int(m.group(1) or m.group(2))
    per_stack = bool(re.search(r"\bstacks?\b|\bstk\b|[/\s]st\b|\dstack", text, re.I))
    each = bool(re.search(r"\bea(ch)?\b", text, re.I))
    return qty, per_stack, each


def copper_to_str(c):
    if c is None:
        return "-"
    c = int(round(c))
    parts = []
    p, c = divmod(c, 1_000_000)
    g, c = divmod(c, 10_000)
    s, c = divmod(c, 100)
    if p: parts.append(f"{p}p")
    if g: parts.append(f"{g}g")
    if s: parts.append(f"{s}s")
    if c: parts.append(f"{c}c")
    return " ".join(parts) or "0c"


def fold_ocr_lines(text):
    """OCR wraps long chat lines. Re-join: a new entry starts with '<Name> auctions/says/...'."""
    out = []
    for raw in str(text).splitlines():
        line = raw.strip()
        if not line:
            continue
        # strip a leading timestamp like "[12:34:56]" or "12:34"
        line = re.sub(r"^\[?\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]m)?\]?\s*", "", line, flags=re.I)
        if SPEAKER_RE.match(line) or not out:
            out.append(line)
        else:
            out[-1] += " " + line
    return [l for l in out if re.search(r"\bauctions?\b", l, re.I)]


def clean_item_name(s):
    s = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9)]+$", "", str(s))
    return re.sub(r"\s+", " ", s).strip()


def _resolve(name, items):
    hit = items.get(norm(name))
    return (hit, True) if hit else (name, False)


def parse_line(raw, items):
    """Parse one auction line. Returns a list of listing dicts (may be empty)."""
    line = str(raw).strip()
    m = LINE_RE.match(line)
    if not m:
        return []
    player = re.sub(r"[^A-Za-z']", "", m.group(1)) or m.group(1)
    msg = m.group(2).strip()

    intent = None
    im = INTENT_RE.match(msg)
    if im:
        t = im.group(1).lower()
        key = re.sub(r"[\s.]+", "", t) if t.startswith("w") else re.sub(r"\s+", " ", t)
        intent = INTENTS.get(key)
        msg = msg[im.end():].strip()

    brackets = [(x.group(1).strip(), x.start(), x.end()) for x in BRACKET_RE.finditer(msg)]
    # Ignore bracket groups that are just quantities/prices, e.g. "(x20)" or "(5s)".
    brackets = [b for b in brackets if re.search(r"[A-Za-z]{3,}", COIN_RE.sub("", b[0]))]
    qty, per_stack, each = parse_qty(msg)
    coins_anywhere = parse_coins(msg)

    assumed = False
    if not intent:
        if re.search(r"\bworth\b", msg, re.I) or msg.rstrip().endswith("?"):
            intent = "inquiry"
        else:
            intent, assumed = "sell", True

    out = []

    def add(raw_name, price, item_qty=None, window=None):
        if intent == "inquiry" and price is None:
            return
        name = clean_item_name(raw_name)
        if not name or len(name) < 3:
            return
        rname, matched = _resolve(name, items)
        q = item_qty if item_qty is not None else qty
        stk, ea = per_stack, each
        if window is not None:  # multi-item line: read stack/each from this item's own slice
            _q, stk, ea = parse_qty(window)
        unit = None
        if price is not None:
            unit = price / q if (q and q > 1 and not ea and not stk) else price
        out.append({
            "player": player, "intent": intent, "item": rname, "matched": matched,
            "price": price, "unit": round(unit) if unit is not None else None,
            "qty": q, "per_stack": stk, "assumed": assumed, "raw": line,
        })

    if len(brackets) == 1:
        add(brackets[0][0], coins_anywhere)
        return out

    if len(brackets) > 1:
        priced = []
        for i, (name, _s, end) in enumerate(brackets):
            stop = brackets[i + 1][1] if i + 1 < len(brackets) else len(msg)
            window = msg[end:stop]
            wq = re.search(r"(?:\bx\s*(\d+))|(?:\b(\d+)\s*x\b)", window, re.I)
            priced.append((name, parse_coins(window), int(wq.group(1) or wq.group(2)) if wq else None, window))
        has_price = any(p[1] is not None for p in priced)
        for name, price, wq, window in priced:
            add(name, price if has_price else None, wq, window)
        return out

    # No brackets: freeform ("wts copper ore 4s a stack"). Only accept known item names.
    leftover = COIN_RE.sub(" ", msg)
    leftover = re.sub(r"(?:x\s*\d+)|(?:\d+\s*x\b)|\dstack", " ", leftover, flags=re.I)
    words = [w for w in leftover.split() if re.sub(r"[^a-z]", "", w.lower())
             and re.sub(r"[^a-z]", "", w.lower()) not in QUALIFIERS]
    if not words:
        return out
    cand = " ".join(words)
    if cand.lower() in ABBREVIATIONS:
        add(ABBREVIATIONS[cand.lower()], coins_anywhere)
        return out
    # try longest known-item phrase from any starting word
    for start in range(len(words)):
        for end in range(len(words), start, -1):
            sub = " ".join(words[start:end])
            if norm(sub) in items:
                lead = re.search(r"\b(\d+)\s+" + re.escape(words[start]) + r"\b", msg, re.I)
                add(sub, coins_anywhere, int(lead.group(1)) if lead and not qty else None)
                return out
    return out


def parse_text(text, items):
    """Full OCR text block -> list of listings."""
    listings = []
    for line in fold_ocr_lines(text):
        listings.extend(parse_line(line, items))
    return listings
