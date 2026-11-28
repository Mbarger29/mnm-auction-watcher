"""
MnM Auction Watcher - personal price tracker for Monsters & Memories.

Reads the /auction chat window off your own screen (screenshot + OCR, read-only,
never touches the game), parses the listings, and keeps a local price history so
you can look up roughly what things go for on your server.

Run:  python mnm_auction_watcher.py     (or double-click START.bat on Windows)
"""

import csv
import ctypes
import hashlib
import json
import os
import queue
import shutil
import sqlite3
import statistics
import sys
import threading
import time
import tkinter as tk
import re
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

try:
    import mss
    from PIL import Image, ImageOps, ImageTk
    import pytesseract
except ImportError as e:  # pragma: no cover
    print("Missing a package:", e, "\nRun:  pip install -r requirements.txt")
    sys.exit(1)

import auction_parser as ap
import categories
import mnmdb

_MSS = getattr(mss, "MSS", None) or mss.mss  # newer mss renamed the class

APP_NAME = "MnM Auction Watcher"
APP_VERSION = "1.6.0"
UPDATE_REPO = "Mbarger29/mnm-auction-watcher"  # "owner/repo" on GitHub; the app checks its latest release for updates
DB_SCHEMA = 1  # bump only if the database layout changes (older versions then warn instead of breaking it)
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "MnMAuctionWatcher")
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
DB_PATH = os.path.join(DATA_DIR, "auctions.db")
MNMDB_CACHE = os.path.join(DATA_DIR, "mnmdb_auctions.json")
DEDUPE_MINUTES = 60  # the same player re-posting the same item+price within this window counts once

DEFAULT_CONFIG = {
    "server": "Estaire",
    "region": None,          # [left, top, width, height] in screen pixels
    "interval": 10,          # seconds between scans
    "scale": 3,              # upscale factor before OCR
    "threshold": True,       # black/white the image before OCR
    "tesseract": "",
    "db_folder": "",         # where auctions.db lives; empty = the default data folder
    "wiki": "https://monstersandmemories.miraheze.org",
    "mnmdb_auto": True,      # refresh MnMdb (Trem) reference prices automatically
    "check_updates": True,   # look for a newer release on GitHub at startup
    "watchlist": [],         # items to alert on - see WatchTab
    "alert_sound": True,
    "alert_popup": True,
    "alert_flash": True,
}

# Make Tk use real screen pixels on high-DPI Windows displays, so the box you drag
# matches what gets captured.
if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# ----------------------------------------------------------------- config / db
def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    cfg["watchlist"] = [dict(r) for r in (cfg.get("watchlist") or []) if isinstance(r, dict) and r.get("item")]
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def find_tesseract(cfg):
    candidates = [cfg.get("tesseract") or "", shutil.which("tesseract") or "",
                  r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                  r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                  os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Tesseract-OCR", "tesseract.exe")]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def db_file(cfg):
    """Full path of the database for this config (a chosen folder, e.g. an SD card, or the default)."""
    folder = (cfg or {}).get("db_folder") or ""
    return os.path.join(folder, "auctions.db") if folder else DB_PATH


def db_connect(path=None):
    con = sqlite3.connect(path or DB_PATH, timeout=10)
    # Classic rollback journal instead of WAL: no extra -wal/-shm files left beside the
    # database, which is safer on SD cards and USB drives that might get pulled out.
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("""CREATE TABLE IF NOT EXISTS listings (
        id INTEGER PRIMARY KEY, server TEXT, player TEXT, intent TEXT, item TEXT,
        matched INTEGER, price INTEGER, unit INTEGER, qty INTEGER, per_stack INTEGER,
        raw TEXT, first_seen REAL, last_seen REAL, sightings INTEGER DEFAULT 1)""")
    con.execute("CREATE INDEX IF NOT EXISTS ix_item ON listings(server, item)")
    con.execute("CREATE INDEX IF NOT EXISTS ix_seen ON listings(last_seen)")
    con.execute("""CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY, server TEXT, item TEXT, player TEXT, intent TEXT, price INTEGER,
        per_stack INTEGER, note TEXT, raw TEXT, at REAL)""")
    if con.execute("PRAGMA user_version").fetchone()[0] < DB_SCHEMA:
        con.execute(f"PRAGMA user_version={DB_SCHEMA}")
        con.commit()
    return con


def store_listings(con, server, listings, now=None):
    """Insert new listings; repeats of the same post within DEDUPE_MINUTES just bump last_seen."""
    now = now or time.time()
    new = 0
    for l in listings:
        row = con.execute(
            """SELECT id FROM listings WHERE server=? AND player=? AND intent=? AND item=?
               AND price IS ? AND per_stack=? AND last_seen>=? ORDER BY last_seen DESC LIMIT 1""",
            (server, l["player"], l["intent"], l["item"], l["price"], int(l["per_stack"]),
             now - DEDUPE_MINUTES * 60)).fetchone()
        l["is_new"] = not row
        if row:
            con.execute("UPDATE listings SET last_seen=?, sightings=sightings+1 WHERE id=?", (now, row[0]))
        else:
            con.execute(
                """INSERT INTO listings (server, player, intent, item, matched, price, unit, qty,
                   per_stack, raw, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (server, l["player"], l["intent"], l["item"], int(l["matched"]), l["price"],
                 l["unit"], l["qty"], int(l["per_stack"]), l["raw"], now, now))
            new += 1
    con.commit()
    return new


def trimmed(values):
    """Drop wild outliers (fat-fingered prices) with an IQR fence when there's enough data."""
    v = sorted(values)
    if len(v) < 5:
        return v
    q = statistics.quantiles(v, n=4)
    lo, hi = q[0] - 1.5 * (q[2] - q[0]), q[2] + 1.5 * (q[2] - q[0])
    kept = [x for x in v if lo <= x <= hi]
    return kept or v


# ----------------------------------------------------------------- capture + OCR
def otsu_threshold(gray):
    hist = gray.histogram()
    total = sum(hist)
    sum_all = sum(i * h for i, h in enumerate(hist))
    sum_b = w_b = 0
    best, best_t = 0, 128
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        m_b, m_f = sum_b / w_b, (sum_all - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best:
            best, best_t = between, t
    return best_t


def preprocess(img, scale=3, threshold=True):
    """Chat text is light on a dark game background: grayscale, upscale, make it dark-on-white."""
    gray = ImageOps.grayscale(img)
    if scale and scale > 1:
        gray = gray.resize((gray.width * scale, gray.height * scale), Image.LANCZOS)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    if sum(i * h for i, h in enumerate(gray.histogram())) / max(1, gray.width * gray.height) < 128:
        gray = ImageOps.invert(gray)
    if threshold:
        t = otsu_threshold(gray)
        gray = gray.point(lambda p: 255 if p > t else 0)
    return gray


def grab(region):
    left, top, width, height = region
    with _MSS() as sct:
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def ocr(img):
    return pytesseract.image_to_string(img, config="--oem 3 --psm 6")


class Scanner(threading.Thread):
    """Background loop: screenshot the chat box, OCR it, parse, store. Reports via a queue."""

    def __init__(self, cfg, items, out_q):
        super().__init__(daemon=True)
        self.cfg, self.items, self.q = cfg, items, out_q
        self.stop_evt = threading.Event()
        self.last_hash = None

    def run(self):
        con = db_connect(self.cfg["db_path"])
        while not self.stop_evt.is_set():
            started = time.time()
            try:
                img = grab(self.cfg["region"])
                h = hashlib.md5(img.tobytes()).hexdigest()
                if h != self.last_hash:  # skip OCR when the chat hasn't changed
                    self.last_hash = h
                    text = ocr(preprocess(img, self.cfg["scale"], self.cfg["threshold"]))
                    listings = ap.parse_text(text, self.items)
                    new = store_listings(con, self.cfg["server"], listings)
                    self.q.put(("scan", text, listings, new))
                else:
                    self.q.put(("idle", None, None, 0))
            except Exception as e:  # keep running; show the error
                self.q.put(("error", str(e), None, 0))
            self.stop_evt.wait(max(1, self.cfg["interval"] - (time.time() - started)))
        con.close()

    def stop(self):
        self.stop_evt.set()


# ----------------------------------------------------------------- region picker
class RegionPicker(tk.Toplevel):
    """Dim the whole screen; drag a box over the auction chat window."""

    def __init__(self, master, on_done):
        super().__init__(master)
        self.on_done = on_done
        with _MSS() as sct:
            mon = sct.monitors[0]  # the whole virtual desktop, all monitors
        self.ox, self.oy = mon["left"], mon["top"]
        self.overrideredirect(True)
        self.geometry(f"{mon['width']}x{mon['height']}+{mon['left']}+{mon['top']}")
        self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 0.30)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(self, bg="black", cursor="crosshair", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_text(mon["width"] // 2, 60, fill="white",
                                font=("Segoe UI", 22, "bold"),
                                text="Drag a box around the auction chat window   (Esc to cancel)")
        self.start = None
        self.rect = None
        self.canvas.bind("<ButtonPress-1>", self.down)
        self.canvas.bind("<B1-Motion>", self.move)
        self.canvas.bind("<ButtonRelease-1>", self.up)
        self.bind("<Escape>", lambda e: self.destroy())
        self.focus_force()

    def down(self, e):
        self.start = (e.x_root, e.y_root)
        self.rect = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#00ff66", width=3)

    def move(self, e):
        if self.rect:
            sx, sy = self.start
            self.canvas.coords(self.rect, sx - self.ox, sy - self.oy, e.x_root - self.ox, e.y_root - self.oy)

    def up(self, e):
        if not self.start:
            return
        x1, y1 = self.start
        x2, y2 = e.x_root, e.y_root
        left, top = min(x1, x2), min(y1, y2)
        w, h = abs(x2 - x1), abs(y2 - y1)
        self.destroy()
        if w > 30 and h > 20:
            self.on_done([left, top, w, h])



# ----------------------------------------------------------------- look & feel
BG = "#121211"        # window
SURFACE = "#1a1a19"   # panels, tables, chart surface
CARD = "#242422"      # buttons, headers, inputs
LINE = "#34342f"      # borders / grid
TEXT = "#f0efec"
TEXT2 = "#c3c2b7"
MUTED = "#8f8e86"
ACCENT = "#3987e5"
GOOD = "#0ca30c"
WARN = "#c98500"
# One fixed colour per category (validated dark-mode categorical slots 1-5), so a
# category is the same colour on every chart no matter what's filtered.
CAT_COLORS = {"Crafting": "#3987e5", "Weapons": "#d95926", "Armor": "#199e70",
              "Accessories": "#c98500", "Other": "#d55181"}
CAT_BLURB = {"Crafting": "Ore, bars, hides, gems, herbs, enchantments and other materials",
             "Weapons": "Swords, shields, staves, bows, daggers, maces and more",
             "Armor": "Head, chest, legs, feet, hands, shoulders, wrists and more",
             "Accessories": "Rings, necklaces, earrings and bracelets",
             "Other": "Bags, spells, food, potions and everything else"}
FONT = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
MONO = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"

WINDOWS = {"Last 24 hours": 1, "Last 3 days": 3, "Last 7 days": 7, "Last 30 days": 30, "All time": None}


def setup_style(root):
    root.configure(bg=BG)
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=BG, foreground=TEXT, fieldbackground=CARD, bordercolor=LINE,
                 lightcolor=LINE, darkcolor=LINE, troughcolor=SURFACE, font=(FONT, 10), focuscolor=ACCENT)
    st.configure("TFrame", background=BG)
    st.configure("Card.TFrame", background=SURFACE)
    st.configure("TLabel", background=BG, foreground=TEXT)
    st.configure("Card.TLabel", background=SURFACE, foreground=TEXT)
    st.configure("Muted.TLabel", background=BG, foreground=MUTED)
    st.configure("CardMuted.TLabel", background=SURFACE, foreground=MUTED)
    st.configure("Title.TLabel", background=BG, foreground=TEXT, font=(FONT, 15, "bold"))
    st.configure("H2.TLabel", background=SURFACE, foreground=TEXT, font=(FONT, 12, "bold"))
    st.configure("Kpi.TLabel", background=SURFACE, foreground=TEXT, font=(FONT, 22, "bold"))
    st.configure("TButton", background=CARD, foreground=TEXT, borderwidth=1, padding=(12, 6), relief="flat")
    st.map("TButton", background=[("pressed", LINE), ("active", "#2e2e2b")])
    st.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", bordercolor=ACCENT)
    st.map("Accent.TButton", background=[("pressed", "#2a6cc0"), ("active", "#4a95ee")])
    st.configure("Stop.TButton", background="#7a2a2a", foreground="#ffffff", bordercolor="#7a2a2a")
    st.map("Stop.TButton", background=[("active", "#913434")])
    st.configure("Seg.TRadiobutton", background=CARD, foreground=TEXT2, padding=(14, 6), indicatorsize=0)
    st.map("Seg.TRadiobutton", background=[("selected", ACCENT), ("active", "#2e2e2b")],
           foreground=[("selected", "#ffffff")])
    st.layout("Seg.TRadiobutton", [("Radiobutton.padding", {"children": [("Radiobutton.label", {"sticky": "nswe"})], "sticky": "nswe"})])
    for w in ("TEntry", "TCombobox", "TSpinbox"):
        st.configure(w, fieldbackground=CARD, foreground=TEXT, background=CARD, arrowcolor=TEXT2,
                     insertcolor=TEXT, padding=5, selectbackground=ACCENT, selectforeground="#fff")
    st.map("TCombobox", fieldbackground=[("readonly", CARD)], foreground=[("readonly", TEXT)],
           selectbackground=[("readonly", CARD)], selectforeground=[("readonly", TEXT)])
    root.option_add("*TCombobox*Listbox.background", CARD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.font", (FONT, 10))
    st.configure("TCheckbutton", background=BG, foreground=TEXT)
    st.configure("Card.TCheckbutton", background=SURFACE, foreground=TEXT2)
    st.map("Card.TCheckbutton", background=[("active", SURFACE)])
    st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
    st.configure("TNotebook.Tab", background=BG, foreground=MUTED, padding=(16, 8), borderwidth=0,
                 font=(FONT, 10, "bold"))
    st.map("TNotebook.Tab", background=[("selected", SURFACE), ("active", CARD)],
           foreground=[("selected", TEXT), ("active", TEXT2)])
    st.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=TEXT, rowheight=28,
                 borderwidth=0, font=(FONT, 10))
    st.map("Treeview", background=[("selected", "#24476f")], foreground=[("selected", "#ffffff")])
    st.configure("Treeview.Heading", background=CARD, foreground=TEXT2, relief="flat", padding=(8, 6),
                 font=(FONT, 9, "bold"))
    st.map("Treeview.Heading", background=[("active", "#2e2e2b")])
    st.configure("Vertical.TScrollbar", background="#3a3a36", troughcolor=SURFACE, arrowcolor=TEXT2,
                 borderwidth=0, bordercolor=SURFACE, lightcolor="#3a3a36", darkcolor="#3a3a36", gripcount=0)
    st.map("Vertical.TScrollbar", background=[("active", "#4a4a45")])


def dark_titlebar(win):
    """Ask Windows 10/11 for a dark title bar to match."""
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
    except Exception:
        pass


def make_tree(parent, cols):
    """cols: list of (key, heading, width, anchor). Returns (frame, tree)."""
    frame = ttk.Frame(parent, style="Card.TFrame")
    tree = ttk.Treeview(frame, columns=[c[0] for c in cols], show="headings", selectmode="browse")
    for key, head, width, anchor in cols:
        tree.heading(key, text=head, anchor=anchor)
        tree.column(key, width=width, anchor=anchor, stretch=key in ("item", "people", "raw"))
    sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")
    tree.tag_configure("odd", background="#1f1f1d")
    tree.tag_configure("unmatched", foreground=WARN)
    return frame, tree


def styled_text(parent, height):
    return tk.Text(parent, height=height, wrap="word", font=(MONO, 10), bg=SURFACE, fg=TEXT,
                   insertbackground=TEXT, relief="flat", padx=10, pady=8, highlightthickness=1,
                   highlightbackground=LINE, highlightcolor=LINE)


def fmt_c(c):
    return ap.copper_to_str(c) if c else "-"


def people_str(names, limit=4):
    return ", ".join(names[:limit]) + (f"  +{len(names) - limit} more" if len(names) > limit else "")


def wiki_url(base, item):
    """MediaWiki 'Go' search: jumps straight to the item's page when one exists (any capitalisation),
    otherwise shows the wiki's search results - handy for OCR'd or brand-new item names."""
    base = (base or DEFAULT_CONFIG["wiki"]).rstrip("/")
    return f"{base}/w/index.php?" + urllib.parse.urlencode({"search": item, "title": "Special:Search", "go": "Go"})


def item_menu(widget, event, item, on_posts, app, side="sell", per_stack=False):
    """Right-click menu for an item row."""
    m = tk.Menu(widget, tearoff=0, bg=CARD, fg=TEXT, activebackground=ACCENT, activeforeground="#fff",
                bd=0, font=(FONT, 10))
    if on_posts:
        m.add_command(label="Show all posts", command=on_posts)
    m.add_command(label="Open wiki page", command=lambda: app.open_wiki(item))
    m.add_command(label="Watch this item...", command=lambda: app.add_watch(item, side, per_stack))
    m.add_separator()
    m.add_command(label="Copy item name", command=lambda: (widget.clipboard_clear(), widget.clipboard_append(item)))
    try:
        m.tk_popup(event.x_root, event.y_root)
    finally:
        m.grab_release()


def diff_pct(mine, ref):
    if not mine or not ref:
        return None
    return (mine - ref) / ref * 100


def diff_str(pct, few=False):
    """Compact: '▲ 18%' (yours is higher), '▼ 5%' (lower), '≈ same'. few = thin Trem data -> '*'."""
    if pct is None:
        return "-"
    txt = "≈ same" if abs(pct) < 5 else f"{'▲' if pct > 0 else '▼'} {abs(pct):.0f}%"
    return txt + ("  *" if few else "")


def fmt_ref(c):
    """Averages come out like 1g 33s 33c - keep the two biggest coins so they read as a ballpark."""
    if not c:
        return "-"
    parts = ap.copper_to_str(round(c)).split()
    return " ".join(parts[:2])


def ago(ts):
    s = time.time() - ts
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} hr ago"
    return datetime.fromtimestamp(ts).strftime("%b %d")


def summarize(rows):
    """Group listing rows by (item, per-stack) -> price stats + who posted them."""
    groups = {}
    for r in rows:
        key = (r["item"], r["per_stack"])
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"item": r["item"], "per_stack": r["per_stack"], "cat": r["cat"], "sub": r["sub"],
                               "vals": [], "n": 0, "last": 0, "matched": r["matched"], "people": {}}
        g["n"] += 1
        g["last"] = max(g["last"], r["last_seen"])
        g["people"][r["player"]] = max(g["people"].get(r["player"], 0), r["last_seen"])
        v = r["price"] if r["per_stack"] else r["unit"]
        if v:
            g["vals"].append(v)
    out = []
    for g in groups.values():
        vals = trimmed(g["vals"])
        g["low"] = min(vals) if vals else None
        g["median"] = statistics.median(vals) if vals else None
        g["high"] = max(vals) if vals else None
        g["names"] = [p for p, _ in sorted(g["people"].items(), key=lambda x: -x[1])]
        out.append(g)
    return out


# ----------------------------------------------------------------- listing tabs
class ListingTab(ttk.Frame):
    """One category of WTS listings (or, with intent='buy', the WTB board)."""

    def __init__(self, master, app, category=None, intent="sell"):
        super().__init__(master, style="Card.TFrame", padding=14)
        self.app, self.category, self.intent = app, category, intent
        self.rows = []
        buying = intent == "buy"
        title = "Buying (WTB)" if buying else category
        blurb = "What people are asking to buy, and what they're offering" if buying else CAT_BLURB[category]

        head = ttk.Frame(self, style="Card.TFrame")
        head.pack(fill="x")
        if not buying:
            tk.Frame(head, bg=CAT_COLORS[category], width=6, height=34).pack(side="left", padx=(0, 10))
        tb = ttk.Frame(head, style="Card.TFrame")
        tb.pack(side="left")
        ttk.Label(tb, text=title, style="H2.TLabel").pack(anchor="w")
        ttk.Label(tb, text=blurb, style="CardMuted.TLabel").pack(anchor="w")
        self.count_lbl = ttk.Label(head, text="", style="CardMuted.TLabel")
        self.count_lbl.pack(side="right")

        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", pady=(12, 10))
        ttk.Label(bar, text="Search", style="CardMuted.TLabel").pack(side="left")
        self.search = tk.StringVar()
        ttk.Entry(bar, textvariable=self.search, width=26).pack(side="left", padx=(6, 14))
        self.search.trace_add("write", lambda *a: self.render())
        if buying:
            ttk.Label(bar, text="Category", style="CardMuted.TLabel").pack(side="left")
            self.cat_var = tk.StringVar(value="All categories")
            cb = ttk.Combobox(bar, textvariable=self.cat_var, state="readonly", width=15,
                              values=["All categories"] + categories.CATEGORIES)
            cb.pack(side="left", padx=(6, 14))
            cb.bind("<<ComboboxSelected>>", lambda e: (self.type_var.set("All types"), self.render()))
        ttk.Label(bar, text="Type", style="CardMuted.TLabel").pack(side="left")
        self.type_var = tk.StringVar(value="All types")
        self.type_cb = ttk.Combobox(bar, textvariable=self.type_var, state="readonly", width=18, values=["All types"])
        self.type_cb.pack(side="left", padx=6)
        self.type_cb.bind("<<ComboboxSelected>>", lambda e: self.render())

        who = "Buyers" if buying else "Sellers"
        cols = [("item", "Item", 250, "w")]
        if buying:
            cols.append(("cat", "Category", 100, "w"))
        cols += [("sub", "Type", 140, "w"), ("per", "Per", 55, "w"), ("n", "Posts", 62, "e"),
                 ("low", "Low", 75, "e"), ("median", "Typical", 80, "e"), ("high", "High", 75, "e"),
                 ("ref", "Trem avg", 85, "e"), ("vs", "vs Trem", 80, "w"),
                 ("people", who, 180, "w"), ("last", "Last seen", 85, "w")]
        frame, self.tree = make_tree(self, cols)
        frame.pack(fill="both", expand=True)
        for key, *_ in cols:
            self.tree.heading(key, command=lambda k=key: self.sort_by(k))
        self.tree.bind("<Double-1>", self.open_detail)
        self.tree.bind("<Button-3>", self.right_click)
        self.tree.bind("<Control-Button-1>", self.ctrl_click)
        self.sort_key, self.sort_rev = "n", True
        foot = ("Typical = median asking price. Trem avg = 10-day average on Trem from MnMdb. "
                "Double-click a row for every post; right-click or Ctrl+click for the wiki.")
        ttk.Label(self, text=foot + " Orange names may be OCR misreads. * = under 3 Trem posts, rough guide only.",
                  style="CardMuted.TLabel", wraplength=1150).pack(anchor="w", pady=(8, 0))
        self.empty = ttk.Label(self, text="", style="CardMuted.TLabel")

    def set_rows(self, rows):
        self.rows = [r for r in rows if (r["intent"] == "buy" if self.intent == "buy" else r["intent"] == "sell")
                     and (self.category is None or r["cat"] == self.category)]
        self.render()

    def render(self):
        rows = self.rows
        if self.intent == "buy" and self.cat_var.get() != "All categories":
            rows = [r for r in rows if r["cat"] == self.cat_var.get()]
        subs = sorted({r["sub"] for r in rows})
        self.type_cb["values"] = ["All types"] + subs
        if self.type_var.get() not in self.type_cb["values"]:
            self.type_var.set("All types")
        if self.type_var.get() != "All types":
            rows = [r for r in rows if r["sub"] == self.type_var.get()]
        q = self.search.get().strip().lower()
        if q:
            rows = [r for r in rows if q in r["item"].lower() or q in r["player"].lower()]
        groups = summarize(rows)
        for g in groups:
            g["ref"] = self.app.ref_price(g["item"], g["per_stack"], self.intent)
            g["vs"] = diff_pct(g["median"], g["ref"])
            g["few"] = self.app.ref_few(g["item"], self.intent)
        k = self.sort_key
        keyf = {"item": lambda g: g["item"].lower(), "cat": lambda g: g["cat"], "sub": lambda g: g["sub"],
                "per": lambda g: g["per_stack"], "n": lambda g: g["n"], "last": lambda g: g["last"],
                "people": lambda g: len(g["names"])}.get(k, lambda g: g[k] if g[k] is not None else -1e18)
        groups.sort(key=keyf, reverse=self.sort_rev)
        self.tree.delete(*self.tree.get_children())
        for i, g in enumerate(groups):
            vals = [g["item"]]
            if self.intent == "buy":
                vals.append(g["cat"])
            vals += [g["sub"], "stack" if g["per_stack"] else "each", g["n"], fmt_c(g["low"]), fmt_c(g["median"]),
                     fmt_c(g["high"]), fmt_ref(g["ref"]), diff_str(g["vs"], g["few"]), people_str(g["names"]), ago(g["last"])]
            tags = ["odd"] if i % 2 else []
            if not g["matched"]:
                tags.append("unmatched")
            self.tree.insert("", "end", iid=f"{int(g['per_stack'])}|{g['item']}", values=vals, tags=tags)
        self.count_lbl.config(text=f"{len(groups)} items  |  {len(rows)} posts")

    def sort_by(self, key):
        self.sort_rev = not self.sort_rev if self.sort_key == key else key not in ("item", "cat", "sub", "people")
        self.sort_key = key
        self.render()

    def _row_at(self, e):
        iid = self.tree.identify_row(e.y)
        if iid:
            self.tree.selection_set(iid)
            stk, item = iid.split("|", 1)
            return item, int(stk)
        return None, None

    def right_click(self, e):
        item, stk = self._row_at(e)
        if item:
            item_menu(self.tree, e, item, lambda: self.app.show_detail(item, stk, self.intent), self.app,
                      self.intent, bool(stk))

    def ctrl_click(self, e):
        item, _ = self._row_at(e)
        if item:
            self.app.open_wiki(item)
        return "break"

    def open_detail(self, _e):
        sel = self.tree.selection()
        if sel:
            stk, item = sel[0].split("|", 1)
            self.app.show_detail(item, int(stk), self.intent)


# ----------------------------------------------------------------- overview
class Overview(ttk.Frame):
    PIE = 250

    def __init__(self, master, app):
        super().__init__(master, style="TFrame", padding=(0, 4))
        self.app = app
        self.rows = []
        self.selected = None
        self.hover = None

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 10))
        self.mode = tk.StringVar(value="sell")
        seg = ttk.Frame(top)
        seg.pack(side="left")
        for val, txt in (("sell", "Being sold (WTS)"), ("buy", "Wanted (WTB)")):
            ttk.Radiobutton(seg, text=txt, value=val, variable=self.mode, style="Seg.TRadiobutton",
                            command=self.render).pack(side="left")
        self.window_lbl = ttk.Label(top, text="", style="Muted.TLabel")
        self.window_lbl.pack(side="right")

        kpis = ttk.Frame(self)
        kpis.pack(fill="x")
        self.kpi = {}
        for i, (key, label) in enumerate((("posts", "Posts"), ("items", "Different items"),
                                          ("sellers", "Sellers"), ("buyers", "Buyers"))):
            card = ttk.Frame(kpis, style="Card.TFrame", padding=(16, 12))
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            kpis.columnconfigure(i, weight=1)
            ttk.Label(card, text=label, style="CardMuted.TLabel").pack(anchor="w")
            self.kpi[key] = ttk.Label(card, text="0", style="Kpi.TLabel")
            self.kpi[key].pack(anchor="w")

        mid = ttk.Frame(self)
        mid.pack(fill="both", expand=True, pady=(10, 0))
        mid.columnconfigure(0, weight=5)
        mid.columnconfigure(1, weight=6)
        mid.rowconfigure(0, weight=1)

        left = ttk.Frame(mid, style="Card.TFrame", padding=16)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.pie_title = ttk.Label(left, text="", style="H2.TLabel")
        self.pie_title.pack(anchor="w")
        ttk.Label(left, text="Share of posts by category. Click a slice to break it down.",
                  style="CardMuted.TLabel").pack(anchor="w")
        body = ttk.Frame(left, style="Card.TFrame")
        body.pack(fill="both", expand=True, pady=(10, 0))
        self.canvas = tk.Canvas(body, width=self.PIE + 20, height=self.PIE + 20, bg=SURFACE, highlightthickness=0)
        self.canvas.pack(side="left", anchor="n")
        self.canvas.bind("<Motion>", self.on_motion)
        self.canvas.bind("<Leave>", lambda e: self.set_hover(None))
        self.canvas.bind("<Button-1>", self.on_click)
        self.legend = ttk.Frame(body, style="Card.TFrame")
        self.legend.pack(side="left", fill="both", expand=True, padx=(16, 0))

        right = ttk.Frame(mid, style="Card.TFrame", padding=16)
        right.grid(row=0, column=1, sticky="nsew")
        self.bar_title = ttk.Label(right, text="", style="H2.TLabel")
        self.bar_title.pack(anchor="w")
        self.bar_sub = ttk.Label(right, text="", style="CardMuted.TLabel")
        self.bar_sub.pack(anchor="w")
        self.bars = tk.Canvas(right, bg=SURFACE, highlightthickness=0, height=240)
        self.bars.pack(fill="both", expand=True, pady=(10, 0))
        self.bars.bind("<Configure>", lambda e: self.draw_bars())

        low = ttk.Frame(self, style="Card.TFrame", padding=16)
        low.pack(fill="both", expand=True, pady=(10, 0))
        self.top_title = ttk.Label(low, text="Most posted items", style="H2.TLabel")
        self.top_title.pack(anchor="w", pady=(0, 8))
        frame, self.top = make_tree(low, [("item", "Item", 260, "w"), ("cat", "Category", 110, "w"),
                                          ("sub", "Type", 140, "w"), ("per", "Per", 55, "w"), ("n", "Posts", 62, "e"),
                                          ("median", "Typical", 95, "e"), ("people", "Who", 260, "w")])
        self.top.configure(height=6)
        frame.pack(fill="both", expand=True)
        self.top.bind("<Double-1>", self.open_top)
        self.top.bind("<Button-3>", self.right_click_top)

    def set_rows(self, rows, window_name):
        self.rows = rows
        self.window_lbl.config(text=f"{self.app.cfg['server']}  |  {window_name}")
        self.render()

    def _mode_rows(self):
        return [r for r in self.rows if r["intent"] == self.mode.get()]

    def render(self):
        rows = self._mode_rows()
        selling = self.mode.get() == "sell"
        self.kpi["posts"].config(text=f"{len(rows):,}")
        self.kpi["items"].config(text=f"{len({r['item'] for r in rows}):,}")
        self.kpi["sellers"].config(text=f"{len({r['player'] for r in self.rows if r['intent'] == 'sell'}):,}")
        self.kpi["buyers"].config(text=f"{len({r['player'] for r in self.rows if r['intent'] == 'buy'}):,}")
        self.pie_title.config(text="What's being sold" if selling else "What people want")
        counts = {c: 0 for c in categories.CATEGORIES}
        for r in rows:
            counts[r["cat"]] += 1
        self.counts = counts
        if self.selected is None or counts.get(self.selected, 0) == 0:
            self.selected = max(counts, key=counts.get) if any(counts.values()) else None
        self.draw_pie()
        self.draw_legend()
        self.draw_bars()
        groups = summarize(rows)
        groups.sort(key=lambda g: -g["n"])
        self.top_title.config(text="Most posted items" + ("" if selling else " (wanted)"))
        self.top.heading("people", text="Sellers" if selling else "Buyers")
        self.top.delete(*self.top.get_children())
        for i, g in enumerate(groups[:25]):
            self.top.insert("", "end", iid=f"{int(g['per_stack'])}|{g['item']}",
                            values=(g["item"], g["cat"], g["sub"], "stack" if g["per_stack"] else "each",
                                    g["n"], fmt_c(g["median"]), people_str(g["names"])), tags=["odd"] if i % 2 else [])

    # pie
    def _slices(self):
        total = sum(self.counts.values())
        out, start = [], 90.0
        for c in categories.CATEGORIES:
            n = self.counts[c]
            if not n:
                continue
            ext = -360.0 * n / total
            out.append((c, n, start, ext))
            start += ext
        return out, total

    def draw_pie(self):
        cv = self.canvas
        cv.delete("all")
        slices, total = self._slices()
        x0 = y0 = 10
        x1 = y1 = 10 + self.PIE
        if not total:
            cv.create_oval(x0, y0, x1, y1, outline=LINE, width=2)
            cv.create_text((x0 + x1) / 2, (y0 + y1) / 2, text="No posts yet\nStart watching to fill this in",
                           fill=MUTED, font=(FONT, 10), justify="center")
            return
        for c, n, start, ext in slices:
            col = CAT_COLORS[c]
            if len(slices) == 1:
                cv.create_oval(x0, y0, x1, y1, fill=col, outline=SURFACE, width=2)
            else:
                cv.create_arc(x0, y0, x1, y1, start=start, extent=ext, style="pieslice",
                              fill=col, outline=SURFACE, width=2)
        if self.hover:
            n = self.counts[self.hover]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            txt = f"{self.hover}\n{n} posts ({n / total:.0%})"
            t = cv.create_text(cx, cy, text=txt, fill=TEXT, font=(FONT, 10, "bold"), justify="center")
            bx = cv.bbox(t)
            r = cv.create_rectangle(bx[0] - 8, bx[1] - 5, bx[2] + 8, bx[3] + 5, fill=BG, outline=LINE)
            cv.tag_raise(t, r)

    def _slice_at(self, x, y):
        import math
        cx = cy = 10 + self.PIE / 2
        dx, dy = x - cx, cy - y
        if dx * dx + dy * dy > (self.PIE / 2) ** 2:
            return None
        ang = math.degrees(math.atan2(dy, dx)) % 360
        slices, _ = self._slices()
        for c, _n, start, ext in slices:
            a = (start - ang) % 360
            if a <= -ext or len(slices) == 1:
                return c
        return None

    def set_hover(self, c):
        if c != self.hover:
            self.hover = c
            self.draw_pie()

    def on_motion(self, e):
        c = self._slice_at(e.x, e.y)
        self.canvas.config(cursor="hand2" if c else "")
        self.set_hover(c)

    def on_click(self, e):
        c = self._slice_at(e.x, e.y)
        if c:
            self.select(c)

    def select(self, c):
        self.selected = c
        self.draw_pie()
        self.draw_legend()
        self.draw_bars()

    def draw_legend(self):
        for w in self.legend.winfo_children():
            w.destroy()
        total = sum(self.counts.values()) or 1
        for c in categories.CATEGORIES:
            n = self.counts[c]
            row = tk.Frame(self.legend, bg=CARD if c == self.selected else SURFACE, cursor="hand2")
            row.pack(fill="x", pady=2)
            sw = tk.Canvas(row, width=14, height=14, bg=row["bg"], highlightthickness=0)
            sw.create_rectangle(1, 1, 13, 13, fill=CAT_COLORS[c], outline="")
            sw.pack(side="left", padx=(8, 8), pady=7)
            name = tk.Label(row, text=c, bg=row["bg"], fg=TEXT if n else MUTED, font=(FONT, 10))
            name.pack(side="left")
            fig = tk.Label(row, text=f"{n}   {n / total:.0%}" if n else "0", bg=row["bg"], fg=TEXT2, font=(FONT, 10))
            fig.pack(side="right", padx=8)
            for w in (row, sw, name, fig):
                w.bind("<Button-1>", lambda e, c=c: self.select(c) if self.counts[c] else None)

    # ranked bars (types inside the selected category)
    def draw_bars(self):
        cv = self.bars
        cv.delete("all")
        c = self.selected
        self.bar_title.config(text=f"Types of {c.lower()}" if c else "Types")
        if not c:
            self.bar_sub.config(text="")
            return
        rows = [r for r in self._mode_rows() if r["cat"] == c]
        counts = {}
        for r in rows:
            counts[r["sub"]] = counts.get(r["sub"], 0) + 1
        ranked = sorted(counts.items(), key=lambda x: -x[1])
        if len(ranked) > 8:
            rest = sum(n for _, n in ranked[7:])
            ranked = ranked[:7] + [("Other types", rest)]
        self.bar_sub.config(text=f"{len(rows)} posts in {c}, by type")
        w = max(cv.winfo_width(), 300)
        import tkinter.font as tkfont
        f = tkfont.Font(family=FONT, size=10)
        label_w = max([f.measure(sub) for sub, _ in ranked] + [60]) + 16
        num_w, h, gap = 44, 22, 8
        maxn = max((n for _, n in ranked), default=1)
        col = CAT_COLORS[c]
        for i, (sub, n) in enumerate(ranked):
            y = 4 + i * (h + gap)
            cv.create_text(label_w - 10, y + h / 2, text=sub, anchor="e", fill=TEXT2, font=(FONT, 10))
            bw = max(4, (w - label_w - num_w) * n / maxn)
            r = 4
            x0, x1 = label_w, label_w + bw
            # bar anchored on the baseline (left), rounded at the data end
            cv.create_rectangle(x0, y, x1 - r, y + h, fill=col, outline="")
            cv.create_oval(x1 - 2 * r, y, x1, y + 2 * r, fill=col, outline="")
            cv.create_oval(x1 - 2 * r, y + h - 2 * r, x1, y + h, fill=col, outline="")
            cv.create_rectangle(x1 - r, y + r, x1, y + h - r, fill=col, outline="")
            cv.create_text(x1 + 8, y + h / 2, text=str(n), anchor="w", fill=TEXT, font=(FONT, 10))
        cv.configure(height=max(60, len(ranked) * (h + gap) + 8))

    def right_click_top(self, e):
        iid = self.top.identify_row(e.y)
        if iid:
            self.top.selection_set(iid)
            stk, item = iid.split("|", 1)
            item_menu(self.top, e, item, lambda: self.app.show_detail(item, int(stk), self.mode.get()), self.app,
                      self.mode.get(), bool(int(stk)))

    def open_top(self, _e):
        sel = self.top.selection()
        if sel:
            stk, item = sel[0].split("|", 1)
            self.app.show_detail(item, int(stk), self.mode.get())


# ----------------------------------------------------------------- compare with MnMdb
class CompareTab(ttk.Frame):
    """Your server's prices next to Trem's averages from MnMdb."""
    SHOW = ["Items on both", "Cheaper here", "Pricier here", "All MnMdb items"]

    def __init__(self, master, app):
        super().__init__(master, style="Card.TFrame", padding=14)
        self.app = app
        self.rows = []
        head = ttk.Frame(self, style="Card.TFrame")
        head.pack(fill="x")
        tb = ttk.Frame(head, style="Card.TFrame")
        tb.pack(side="left")
        self.title_lbl = ttk.Label(tb, text="", style="H2.TLabel")
        self.title_lbl.pack(anchor="w")
        self.src_lbl = ttk.Label(tb, text="", style="CardMuted.TLabel")
        self.src_lbl.pack(anchor="w")
        self.upd_btn = ttk.Button(head, text="Update MnMdb prices", command=lambda: app.update_mnmdb(manual=True))
        self.upd_btn.pack(side="right")

        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", pady=(12, 10))
        self.side = tk.StringVar(value="sell")
        seg = ttk.Frame(bar, style="Card.TFrame")
        seg.pack(side="left", padx=(0, 14))
        for val, txt in (("sell", "Selling (WTS)"), ("buy", "Buying (WTB)")):
            ttk.Radiobutton(seg, text=txt, value=val, variable=self.side, style="Seg.TRadiobutton",
                            command=self.render).pack(side="left")
        ttk.Label(bar, text="Search", style="CardMuted.TLabel").pack(side="left")
        self.search = tk.StringVar()
        ttk.Entry(bar, textvariable=self.search, width=22).pack(side="left", padx=(6, 14))
        self.search.trace_add("write", lambda *a: self.render())
        ttk.Label(bar, text="Show", style="CardMuted.TLabel").pack(side="left")
        self.show = tk.StringVar(value=self.SHOW[0])
        cb = ttk.Combobox(bar, textvariable=self.show, values=self.SHOW, state="readonly", width=16)
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self.render())
        ttk.Label(bar, text="Category", style="CardMuted.TLabel").pack(side="left", padx=(8, 0))
        self.cat = tk.StringVar(value="All categories")
        cc = ttk.Combobox(bar, textvariable=self.cat, values=["All categories"] + categories.CATEGORIES,
                          state="readonly", width=14)
        cc.pack(side="left", padx=6)
        cc.bind("<<ComboboxSelected>>", lambda e: self.render())

        cols = [("item", "Item", 230, "w"), ("cat", "Category", 95, "w"), ("per", "Per", 50, "w"),
                ("mine", "Yours", 85, "e"), ("myn", "Posts", 60, "e"),
                ("ref", "Trem avg", 90, "e"), ("range", "Trem range (30d)", 150, "e"),
                ("refn", "Trem posts", 100, "e"), ("vs", "Difference", 100, "w")]
        frame, self.tree = make_tree(self, cols)
        frame.pack(fill="both", expand=True)
        for key, *_ in cols:
            self.tree.heading(key, command=lambda k=key: self.sort_by(k))
        self.tree.bind("<Double-1>", self.on_double)
        self.tree.bind("<Button-3>", self.on_right)
        self.sort_key, self.sort_rev = "absvs", True
        ttk.Label(self, style="CardMuted.TLabel", wraplength=1150, text=(
            "Trem prices come from MnMdb (mnm-db.com), which reads the Trem auction channel 24/7: 10-day average "
            "asking price with misreads trimmed. ▲ = your server is pricier (good to sell), ▼ = cheaper (good to buy). "
            "* = under 3 Trem posts, rough guide only.")
        ).pack(anchor="w", pady=(8, 0))

    def set_rows(self, rows):
        self.rows = rows
        self.render()

    def render(self):
        app, side = self.app, self.side.get()
        server = app.cfg["server"]
        self.title_lbl.config(text=f"{server} vs Trem (MnMdb)")
        if app.ref_time:
            self.src_lbl.config(text=f"MnMdb prices from {ago(app.ref_time)}  |  {len(app.ref):,} items on Trem"
                                + ("  |  updating..." if app.ref_busy else ""))
        else:
            self.src_lbl.config(text="No MnMdb prices yet. Click 'Update MnMdb prices'." if not app.ref_busy
                                else "Downloading MnMdb prices...")
        mine = {(g["item"].lower(), g["per_stack"]): g
                for g in summarize([r for r in self.rows if r["intent"] == side])}
        out = []
        for (key, stk), g in mine.items():
            ref = app.ref.get(key)
            out.append(self._row(g["item"], stk, g, ref, side))
        if self.show.get() == "All MnMdb items":
            have = {k for k, _ in mine}
            for key, ref in app.ref.items():
                if key not in have and ref[side]["n30"]:
                    out.append(self._row(ref["name"], False, None, ref, side))
        show, catf = self.show.get(), self.cat.get()
        q = self.search.get().strip().lower()
        if show == "Items on both":
            out = [r for r in out if r["mine"] and r["ref"]]
        elif show == "Cheaper here":
            out = [r for r in out if r["vs"] is not None and r["vs"] <= -5]
        elif show == "Pricier here":
            out = [r for r in out if r["vs"] is not None and r["vs"] >= 5]
        if catf != "All categories":
            out = [r for r in out if r["cat"] == catf]
        if q:
            out = [r for r in out if q in r["item"].lower()]
        k = self.sort_key
        out.sort(key=lambda r: (r[k] is None, r[k].lower() if isinstance(r[k], str) else (r[k] or 0)),
                 reverse=self.sort_rev)
        if self.sort_rev:  # keep blanks at the bottom either way
            out.sort(key=lambda r: r[k] is None)
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(out[:3000]):
            self.tree.insert("", "end", iid=f"{int(r['per_stack'])}|{r['item']}", tags=["odd"] if i % 2 else [],
                             values=(r["item"], r["cat"], "stack" if r["per_stack"] else "each", fmt_c(r["mine"]),
                                     r["myn"] or "-", fmt_ref(r["ref"]), r["range"], r["refn"] or "-", diff_str(r["vs"], r["few"])))

    def _row(self, item, stk, g, ref, side):
        cat, _sub = self.app.catalog.category(item)
        mult = 1
        if stk:
            mult = (ref or {}).get("stack") or 0
        rs = (ref or {}).get(side) or {}
        refp = (rs.get("avg10") if rs.get("avg10") is not None else rs.get("median30"))
        refp = refp * mult if refp is not None and mult else None
        lo, hi = rs.get("low30"), rs.get("high30")
        rng = f"{fmt_ref(lo * mult)} - {fmt_ref(hi * mult)}" if lo is not None and mult else "-"
        my = g["median"] if g else None
        vs = diff_pct(my, refp)
        refn = rs.get("n10") if rs.get("n10") else rs.get("n30")
        few = bool(refp) and (refn or 0) < 3
        # biggest gaps first, but thin Trem data sorts below solid comparisons
        absvs = (abs(vs) / (1000 if few else 1)) if vs is not None else None
        return {"item": item, "cat": cat, "per_stack": stk, "mine": my, "myn": g["n"] if g else 0, "ref": refp,
                "range": rng, "refn": refn, "vs": vs, "few": few, "absvs": absvs}

    def sort_by(self, key):
        key = "absvs" if key == "vs" else key
        self.sort_rev = not self.sort_rev if self.sort_key == key else key not in ("item", "cat", "per")
        self.sort_key = key
        self.render()

    def _sel(self, e=None):
        iid = self.tree.identify_row(e.y) if e is not None else (self.tree.selection() or [None])[0]
        if not iid:
            return None, None
        self.tree.selection_set(iid)
        stk, item = iid.split("|", 1)
        return item, int(stk)

    def on_double(self, e):
        item, stk = self._sel(e)
        if not item:
            return
        if any(r["item"].lower() == item.lower() and r["intent"] == self.side.get() for r in self.rows):
            self.app.show_detail(item, stk, self.side.get())
        else:
            self.app.open_wiki(item)

    def on_right(self, e):
        item, stk = self._sel(e)
        if item:
            item_menu(self.tree, e, item, lambda: self.on_double(e), self.app, self.side.get(), bool(stk))


# ----------------------------------------------------------------- watchlist & alerts
def watch_matches(rule, item):
    name, want = item.lower(), rule["item"].strip().lower()
    return name == want if rule.get("match", "exact") == "exact" else want in name


def watch_label(rule):
    if rule.get("limit") is None:
        return "any price"
    sign = "at or below" if rule["side"] == "sell" else "at or above"
    return f"{sign} {ap.copper_to_str(rule['limit'])} {rule.get('per', 'each')}"


class Toast(tk.Toplevel):
    """Small always-on-top alert card in the bottom-right corner (shows over borderless games)."""
    W, H = 380, 112

    def __init__(self, app, title, line1, line2, color, on_open, slot):
        super().__init__(app, bg=LINE)
        self.app = app
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 0.97)
        except tk.TclError:
            pass
        self.place_at(slot)
        body = tk.Frame(self, bg=SURFACE)
        body.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Frame(body, bg=color, width=6).pack(side="left", fill="y")
        inner = tk.Frame(body, bg=SURFACE)
        inner.pack(side="left", fill="both", expand=True, padx=12, pady=10)
        top = tk.Frame(inner, bg=SURFACE)
        top.pack(fill="x")
        tk.Label(top, text=title, bg=SURFACE, fg=TEXT, font=(FONT, 11, "bold"), anchor="w").pack(side="left")
        close = tk.Label(top, text="✕", bg=SURFACE, fg=MUTED, cursor="hand2", font=(FONT, 11))
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self.close())
        tk.Label(inner, text=line1, bg=SURFACE, fg=TEXT, font=(FONT, 10), anchor="w").pack(fill="x", pady=(4, 0))
        tk.Label(inner, text=line2, bg=SURFACE, fg=TEXT2, font=(FONT, 9), anchor="w").pack(fill="x")
        link = tk.Label(inner, text="Show posts", bg=SURFACE, fg="#6aa8f0", cursor="hand2", font=(FONT, 9, "underline"))
        link.pack(anchor="w", pady=(4, 0))
        link.bind("<Button-1>", lambda e: (on_open(), self.close()))
        self.after(15000, self.close)

    def place_at(self, slot):
        x = self.winfo_screenwidth() - self.W - 18
        y = self.winfo_screenheight() - (self.H + 12) * (slot + 1) - 50
        self.geometry(f"{self.W}x{self.H}+{x}+{y}")

    def close(self):
        if self in self.app.toasts:
            self.app.toasts.remove(self)
            for i, t in enumerate(self.app.toasts):  # slide the rest down to fill the gap
                t.place_at(i)
        try:
            self.destroy()
        except tk.TclError:
            pass


class WatchDialog:
    """Add or edit one watch."""

    def __init__(self, app, rule=None, item="", side="sell", per_stack=False):
        self.app, self.rule = app, rule
        r = rule or {"item": item, "match": "exact", "side": side, "limit": None,
                     "per": "stack" if per_stack else "each"}
        win = self.win = app._toplevel("Edit watch" if rule else "Add watch")
        win.resizable(False, False)
        win.transient(app)
        f = ttk.Frame(win, padding=18)
        f.pack()
        ttk.Label(f, text="Edit watch" if rule else "Watch an item", style="Title.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))

        ttk.Label(f, text="Item").grid(row=1, column=0, sticky="w")
        self.item = tk.StringVar(value=r["item"])
        self.item_cb = ttk.Combobox(f, textvariable=self.item, width=38)
        self.item_cb.grid(row=1, column=1, columnspan=2, sticky="w", padx=8, pady=4)
        self.item_cb.bind("<KeyRelease>", self.suggest)
        self.item.trace_add("write", lambda *a: self.update_hint())
        self.names = sorted({v for v in app.items.values()})

        ttk.Label(f, text="Match").grid(row=2, column=0, sticky="w")
        self.match = tk.StringVar(value=r.get("match", "exact"))
        mf = ttk.Frame(f)
        mf.grid(row=2, column=1, columnspan=2, sticky="w", padx=8, pady=4)
        for val, txt in (("exact", "This exact item"), ("contains", "Any item with this in the name")):
            ttk.Radiobutton(mf, text=txt, value=val, variable=self.match, style="Seg.TRadiobutton").pack(side="left")

        ttk.Label(f, text="Alert when").grid(row=3, column=0, sticky="w")
        self.side = tk.StringVar(value=r.get("side", "sell"))
        sf = ttk.Frame(f)
        sf.grid(row=3, column=1, columnspan=2, sticky="w", padx=8, pady=4)
        for val, txt in (("sell", "Someone is selling (WTS)"), ("buy", "Someone is buying (WTB)")):
            ttk.Radiobutton(sf, text=txt, value=val, variable=self.side, style="Seg.TRadiobutton",
                            command=self.update_hint).pack(side="left")

        self.limit_lbl = ttk.Label(f, text="")
        self.limit_lbl.grid(row=4, column=0, sticky="w")
        self.limit = tk.StringVar(value=ap.copper_to_str(r["limit"]) if r.get("limit") else "")
        lf = ttk.Frame(f)
        lf.grid(row=4, column=1, columnspan=2, sticky="w", padx=8, pady=4)
        ttk.Entry(lf, textvariable=self.limit, width=14).pack(side="left")
        self.per = tk.StringVar(value=r.get("per", "each"))
        ttk.Combobox(lf, textvariable=self.per, values=["each", "stack"], state="readonly", width=7).pack(side="left", padx=6)
        ttk.Label(lf, text="e.g. 5s, 1g 20s - leave blank for any price", style="Muted.TLabel").pack(side="left", padx=4)
        self.hint = ttk.Label(f, text="", style="Muted.TLabel")
        self.hint.grid(row=5, column=1, columnspan=2, sticky="w", padx=8)

        bf = ttk.Frame(f)
        bf.grid(row=6, column=0, columnspan=3, sticky="e", pady=(16, 0))
        ttk.Button(bf, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(bf, text="Save watch", style="Accent.TButton", command=self.save).pack(side="right", padx=8)
        self.update_hint()
        win.grab_set()
        self.item_cb.focus_set()

    def suggest(self, e=None):
        q = self.item.get().strip().lower()
        if len(q) >= 2 and (e is None or e.keysym not in ("Down", "Up", "Return", "Escape")):
            hits = [n for n in self.names if n.lower().startswith(q)]
            hits += [n for n in self.names if q in n.lower() and n not in hits]
            self.item_cb["values"] = hits[:40]

    def update_hint(self):
        side = self.side.get()
        self.limit_lbl.config(text="Max price" if side == "sell" else "Min offer")
        r = self.app.ref.get(self.item.get().strip().lower())
        rs = r and r[side]
        avg = rs and (rs["avg10"] if rs["avg10"] is not None else rs["median30"])
        if avg:
            stk = f",  {fmt_ref(avg * r['stack'])} per stack of {r['stack']}" if r.get("stack") else ""
            self.hint.config(text=f"Trem average: {fmt_ref(avg)} each{stk}")
        else:
            self.hint.config(text="")

    def save(self):
        item = self.item.get().strip()
        if len(item) < 2:
            messagebox.showwarning(APP_NAME, "Type an item name (or part of one).", parent=self.win)
            return
        txt = self.limit.get().strip()
        limit = None
        if txt:
            limit = ap.parse_coins(txt)
            if limit is None:
                messagebox.showwarning(APP_NAME, "Write the price with coins, like 5s or 1g 20s.", parent=self.win)
                return
        if self.match.get() == "exact":  # tidy capitalisation to the real item name when we know it
            item = self.app.items.get(categories.Catalog.norm(item), item)
        rule = self.rule if self.rule is not None else {"id": int(time.time() * 1000), "on": True, "hits": 0}
        rule.update(item=item, match=self.match.get(), side=self.side.get(), limit=limit, per=self.per.get())
        if self.rule is None:
            self.app.cfg["watchlist"].append(rule)
        save_config(self.app.cfg)
        self.app.watch.render()
        self.win.destroy()


class WatchTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, style="Card.TFrame", padding=14)
        self.app = app
        head = ttk.Frame(self, style="Card.TFrame")
        head.pack(fill="x")
        tb = ttk.Frame(head, style="Card.TFrame")
        tb.pack(side="left")
        ttk.Label(tb, text="Watchlist", style="H2.TLabel").pack(anchor="w")
        ttk.Label(tb, text="Get an alert the moment a watched item is posted. Alerts fire while 'Start watching' is on.",
                  style="CardMuted.TLabel").pack(anchor="w")
        opts = ttk.Frame(head, style="Card.TFrame")
        opts.pack(side="right")
        self.opt = {}
        for key, txt in (("alert_popup", "Pop-up"), ("alert_sound", "Sound"), ("alert_flash", "Flash taskbar")):
            v = tk.BooleanVar(value=app.cfg.get(key, True))
            self.opt[key] = v
            ttk.Checkbutton(opts, text=txt, variable=v, style="Card.TCheckbutton",
                            command=lambda k=key: self.set_opt(k)).pack(side="left", padx=(10, 0))

        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", pady=(12, 8))
        ttk.Button(bar, text="+ Add watch", style="Accent.TButton", command=lambda: app.add_watch()).pack(side="left")
        ttk.Button(bar, text="Edit", command=self.edit).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="Turn on/off", command=self.toggle).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="Remove", command=self.remove).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="Test alert", command=self.test).pack(side="right")

        frame, self.tree = make_tree(self, [("on", "On", 50, "w"), ("item", "Item", 260, "w"),
                                            ("match", "Match", 140, "w"), ("side", "Alert when", 140, "w"),
                                            ("limit", "Price", 200, "w"), ("hits", "Alerts", 70, "e"),
                                            ("last", "Last alert", 110, "w")])
        self.tree.configure(height=7)
        frame.pack(fill="x")
        self.tree.tag_configure("off", foreground=MUTED)
        self.tree.bind("<Double-1>", lambda e: self.edit())
        self.tree.bind("<Delete>", lambda e: self.remove())

        hist = ttk.Frame(self, style="Card.TFrame")
        hist.pack(fill="x", pady=(16, 6))
        ttk.Label(hist, text="Recent alerts", style="H2.TLabel").pack(side="left")
        ttk.Button(hist, text="Clear", command=self.clear).pack(side="right")
        frame2, self.alerts = make_tree(self, [("when", "When", 140, "w"), ("item", "Item", 240, "w"),
                                               ("price", "Price", 110, "e"), ("who", "Who", 120, "w"),
                                               ("side", "Side", 60, "w"), ("note", "Note", 200, "w"),
                                               ("raw", "Original post", 300, "w")])
        frame2.pack(fill="both", expand=True)
        self.alerts.bind("<Double-1>", self.open_alert)
        self.empty = ttk.Label(self, style="CardMuted.TLabel", text="")
        self.empty.pack(anchor="w", pady=(6, 0))
        self.render()

    def set_opt(self, key):
        self.app.cfg[key] = bool(self.opt[key].get())
        save_config(self.app.cfg)

    def _sel(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return next((r for r in self.app.cfg["watchlist"] if str(r["id"]) == sel[0]), None)

    def render(self):
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.app.cfg["watchlist"]):
            tags = (["odd"] if i % 2 else []) + ([] if r.get("on", True) else ["off"])
            self.tree.insert("", "end", iid=str(r["id"]), tags=tags, values=(
                "✓" if r.get("on", True) else "off", r["item"],
                "exact item" if r.get("match") == "exact" else "name contains",
                "selling (WTS)" if r["side"] == "sell" else "buying (WTB)", watch_label(r), r.get("hits", 0),
                ago(r["last"]) if r.get("last") else "-"))
        self.alerts.delete(*self.alerts.get_children())
        rows = self.app.con.execute("""SELECT id, at, item, price, per_stack, player, intent, note, raw FROM alerts
                                       WHERE server=? ORDER BY at DESC LIMIT 300""", (self.app.cfg["server"],))
        n = 0
        for i, (aid, at, item, price, stk, player, intent, note, raw) in enumerate(rows):
            n += 1
            p = (ap.copper_to_str(price) + (" /stack" if stk else "")) if price is not None else "no price"
            self.alerts.insert("", "end", iid=f"{int(stk)}|{intent}|{item}|{aid}", tags=["odd"] if i % 2 else [],
                               values=(datetime.fromtimestamp(at).strftime("%b %d %I:%M %p"), item, p, player,
                                       "WTS" if intent == "sell" else "WTB", note or "", raw))
        if not self.app.cfg["watchlist"]:
            self.empty.config(text="No watches yet. Click '+ Add watch', or right-click any item on the other tabs "
                                   "and choose 'Watch this item...'.")
        else:
            self.empty.config(text="Double-click an alert to see that item's posts. Watches are per server and "
                                   "skip repeat posts (same player, item and price within an hour).")

    def edit(self):
        r = self._sel()
        if r:
            WatchDialog(self.app, rule=r)

    def toggle(self):
        r = self._sel()
        if r:
            r["on"] = not r.get("on", True)
            save_config(self.app.cfg)
            self.render()
            self.tree.selection_set(str(r["id"]))

    def remove(self):
        r = self._sel()
        if r and messagebox.askyesno(APP_NAME, f"Stop watching '{r['item']}'?"):
            self.app.cfg["watchlist"].remove(r)
            save_config(self.app.cfg)
            self.render()

    def clear(self):
        if messagebox.askyesno(APP_NAME, "Clear the alert history for this server?"):
            self.app.con.execute("DELETE FROM alerts WHERE server=?", (self.app.cfg["server"],))
            self.app.con.commit()
            self.render()

    def test(self):
        self.app.notify("Test alert", "This is what an alert looks like", "Watching is ready to go", ACCENT,
                        lambda: None)

    def open_alert(self, e):
        iid = self.alerts.identify_row(e.y)
        if iid:
            stk, intent, rest = iid.split("|", 2)
            item = rest.rsplit("|", 1)[0]
            self.app.show_detail(item, int(stk), intent)


# ----------------------------------------------------------------- main window
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME}  v{APP_VERSION}")
        self.geometry("1240x880")
        self.minsize(1080, 720)
        setup_style(self)
        dark_titlebar(self)
        self.cfg = load_config()
        self.catalog = categories.Catalog()
        self.items = self.catalog.names()
        self.q = queue.Queue()
        self.scanner = None
        self.db_temp = False
        self.db_path = self.open_db_location()
        self.con = db_connect(self.db_path)
        if self.con.execute("PRAGMA user_version").fetchone()[0] > DB_SCHEMA:
            self.after(800, lambda: messagebox.showwarning(APP_NAME, "Your database was last used by a newer "
                       "version of this app. Reading it should be fine, but to be safe use the newer version."))
        self.scans = 0
        self.new_total = 0
        self.last_scan = None
        self.ref, self.ref_time, self.ref_busy = {}, None, False
        self.toasts = []
        self.load_mnmdb_cache()
        self._build()
        self.refresh_all()
        if self.cfg.get("mnmdb_auto", True):
            age = mnmdb.cache_age_hours(MNMDB_CACHE)
            if age is None or age > mnmdb.MAX_AGE_HOURS:
                self.after(1500, self.update_mnmdb)
            self.after(30 * 60 * 1000, self.auto_mnmdb)
        if UPDATE_REPO and self.cfg.get("check_updates", True):
            self.after(3000, self.check_for_update)
        self.after(300, self.poll)
        self.after(60000, self.tick)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        tess = find_tesseract(self.cfg)
        if tess:
            pytesseract.pytesseract.tesseract_cmd = tess
        else:
            self.after(600, self.tesseract_missing)

    # ---- layout
    def _build(self):
        head = ttk.Frame(self, padding=(16, 12, 16, 6))
        head.pack(fill="x")
        ttk.Label(head, text="MnM Auction Watcher", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text=f"v{APP_VERSION}", style="Muted.TLabel").pack(side="left", padx=(8, 0), pady=(6, 0))
        ttk.Button(head, text="Settings", command=self.settings).pack(side="right")
        self.start_btn = ttk.Button(head, text="Start watching", style="Accent.TButton", command=self.toggle)
        self.start_btn.pack(side="right", padx=8)
        ttk.Button(head, text="Test capture", command=self.test_capture).pack(side="right")
        ttk.Button(head, text="Select chat area", command=self.pick_region).pack(side="right", padx=(0, 8))

        st = ttk.Frame(self, padding=(16, 2, 16, 10))
        st.pack(fill="x")
        ttk.Label(st, text="Server", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        self.server_var = tk.StringVar(value=self.cfg["server"])
        srv = ttk.Combobox(st, textvariable=self.server_var, width=10,
                           values=["Estaire", "Trem", "Tilustra", "Vespyra", "Kravvin", "Nunavoth"])
        srv.pack(side="left")
        srv.bind("<<ComboboxSelected>>", lambda e: self.server_changed())
        srv.bind("<Return>", lambda e: self.server_changed())
        srv.bind("<FocusOut>", lambda e: self.server_changed())
        ttk.Label(st, text="Show", style="Muted.TLabel").pack(side="left", padx=(14, 4))
        self.window_var = tk.StringVar(value=self.cfg.get("window", "Last 7 days"))
        wcb = ttk.Combobox(st, textvariable=self.window_var, values=list(WINDOWS), width=12, state="readonly")
        wcb.pack(side="left")
        wcb.bind("<<ComboboxSelected>>", lambda e: (self.cfg.update(window=self.window_var.get()),
                                                    save_config(self.cfg), self.refresh_all()))
        self.dot = tk.Canvas(st, width=12, height=12, bg=BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(22, 6))
        self.status = ttk.Label(st, text="", style="Muted.TLabel")
        self.status.pack(side="left")
        self.interval_var = tk.IntVar(value=self.cfg["interval"])
        ttk.Label(st, text="sec", style="Muted.TLabel").pack(side="right")
        ttk.Spinbox(st, from_=3, to=120, width=4, textvariable=self.interval_var,
                    command=self.interval_changed).pack(side="right", padx=4)
        ttk.Label(st, text="Scan every", style="Muted.TLabel").pack(side="right")

        self.banner = tk.Frame(self, bg="#1d3a5c")  # shown only when an update is out
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        self.overview = Overview(self.nb, self)
        self.nb.add(self.overview, text="Overview")
        self.tabs = []
        for c in categories.CATEGORIES:
            t = ListingTab(self.nb, self, category=c)
            self.nb.add(t, text=c)
            self.tabs.append(t)
        wtb = ListingTab(self.nb, self, intent="buy")
        self.nb.add(wtb, text="Buying (WTB)")
        self.tabs.append(wtb)
        self.watch = WatchTab(self.nb, self)
        self.nb.add(self.watch, text="Watchlist")
        self.compare = CompareTab(self.nb, self)
        self.nb.add(self.compare, text="Compare (MnMdb)")

        live = ttk.Frame(self.nb, style="Card.TFrame", padding=14)
        self.nb.add(live, text="Live feed")
        ttk.Label(live, text="What the last scan read", style="H2.TLabel").pack(anchor="w")
        ttk.Label(live, text="Use this to check the text reading is working.", style="CardMuted.TLabel").pack(anchor="w")
        self.live = styled_text(live, 10)
        self.live.pack(fill="both", expand=True, pady=(8, 12))
        ttk.Label(live, text="Posts found in the last scan", style="H2.TLabel").pack(anchor="w")
        self.found = styled_text(live, 10)
        self.found.configure(wrap="none")
        self.found.pack(fill="both", expand=True, pady=(8, 8))
        bar = ttk.Frame(live, style="Card.TFrame")
        bar.pack(fill="x")
        ttk.Button(bar, text="Export all to CSV", command=self.export_csv).pack(side="right")
        self._set_status()

    # ---- status
    def _set_status(self):
        r = self.cfg.get("region")
        watching = self.scanner is not None
        self.dot.delete("all")
        self.dot.create_oval(1, 1, 11, 11, fill=GOOD if watching else MUTED, outline="")
        parts = ["Watching" if watching else "Stopped",
                 f"chat area {r[2]}x{r[3]}" if r else "chat area not set",
                 f"{self.scans} scans", f"{self.new_total} new posts this session"]
        if self.last_scan:
            parts.append("last scan " + self.last_scan)
        parts.append(("TEMPORARY database: " if self.db_temp else "saving to ") + self.short_path(self.db_path))
        if getattr(self, "err", None):
            parts.append("error: " + self.err)
        self.status.config(text="   |   ".join(parts))

    def tick(self):  # keep "x min ago" fresh
        self.refresh_all()
        self.after(60000, self.tick)

    # ---- data
    def refresh_all(self):
        days = WINDOWS.get(self.window_var.get())
        since = time.time() - days * 86400 if days else 0
        cur = self.con.execute(
            """SELECT item, player, intent, price, unit, qty, per_stack, last_seen, matched FROM listings
               WHERE server=? AND last_seen>=?""", (self.cfg["server"], since))
        rows = []
        for item, player, intent, price, unit, qty, stk, seen, matched in cur:
            cat, sub = self.catalog.category(item)
            rows.append({"item": item, "player": player, "intent": intent, "price": price, "unit": unit,
                         "qty": qty, "per_stack": bool(stk), "last_seen": seen, "matched": matched,
                         "cat": cat, "sub": sub})
        self.overview.set_rows(rows, self.window_var.get())
        for t in self.tabs:
            t.set_rows(rows)
        self.compare.set_rows(rows)
        self.watch.render()

    def server_changed(self):
        v = self.server_var.get().strip() or "Estaire"
        if v != self.cfg["server"]:
            self.cfg["server"] = v
            save_config(self.cfg)
            self.refresh_all()

    def interval_changed(self):
        try:
            self.cfg["interval"] = max(3, int(self.interval_var.get()))
        except (ValueError, tk.TclError):
            return
        save_config(self.cfg)
        if self.scanner:
            self.scanner.cfg["interval"] = self.cfg["interval"]

    def tesseract_missing(self):
        messagebox.showwarning(APP_NAME, "Tesseract OCR wasn't found.\n\nInstall it from:\n"
                               "https://github.com/UB-Mannheim/tesseract/wiki\n\n(keep the default install "
                               "folder), then restart this app - or point to tesseract.exe in Settings.")

    # ---- capture actions
    def pick_region(self):
        self.iconify()
        self.after(250, lambda: RegionPicker(self, self.region_set))

    def region_set(self, region):
        self.deiconify()
        self.cfg["region"] = region
        save_config(self.cfg)
        self._set_status()
        self.test_capture()

    def _ready(self):
        if not self.cfg.get("region"):
            messagebox.showinfo(APP_NAME, "First click 'Select chat area' and drag a box around your auction chat.")
            return False
        if not find_tesseract(self.cfg):
            self.tesseract_missing()
            return False
        return True

    def _toplevel(self, title, size=None):
        win = tk.Toplevel(self, bg=BG)
        win.title(title)
        if size:
            win.geometry(size)
        dark_titlebar(win)
        return win

    def test_capture(self):
        if not self._ready():
            return
        try:
            img = grab(self.cfg["region"])
            proc = preprocess(img, self.cfg["scale"], self.cfg["threshold"])
            text = ocr(proc)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"Capture failed:\n{e}")
            return
        listings = ap.parse_text(text, self.items)
        win = self._toplevel("Test capture")
        f = ttk.Frame(win, padding=14)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="What the app sees", style="Title.TLabel").pack(anchor="w")
        prev = proc.copy()
        prev.thumbnail((900, 280))
        photo = ImageTk.PhotoImage(prev)
        lbl = tk.Label(f, image=photo, bg=BG)
        lbl.image = photo
        lbl.pack(anchor="w", pady=10)
        t = styled_text(f, 16)
        t.configure(width=110)
        t.pack(fill="both", expand=True)
        t.insert("end", "--- Text read ---\n" + text.strip() + f"\n\n--- Posts found: {len(listings)} ---\n"
                 + "\n".join(self._fmt(l) for l in listings))
        if not listings:
            t.insert("end", "\nNothing found yet. Make sure the box covers only the chat text, the auction "
                     "channel is showing, and the game is in Windowed or Borderless mode.")

    def toggle(self):
        if self.scanner:
            self.scanner.stop()
            self.scanner = None
            self.start_btn.config(text="Start watching", style="Accent.TButton")
        else:
            if not self._ready():
                return
            self.interval_changed()
            self.server_changed()
            self.err = None
            self.scanner = Scanner(dict(self.cfg, db_path=self.db_path), self.items, self.q)
            self.scanner.start()
            self.start_btn.config(text="Stop watching", style="Stop.TButton")
        self._set_status()

    def poll(self):
        changed = False
        try:
            while True:
                kind, text, listings, new = self.q.get_nowait()
                if kind == "update":
                    self.show_update_banner(text, listings)
                    continue
                if kind == "mnmdb":
                    self.mnmdb_done(text, listings)
                    continue
                if kind == "error":
                    self.err = text[:80]
                    continue
                self.err = None
                self.scans += 1
                self.last_scan = datetime.now().strftime("%I:%M:%S %p").lstrip("0")
                if kind == "scan":
                    self.check_watches(listings)
                    self.new_total += new
                    changed = changed or new > 0
                    self.live.delete("1.0", "end")
                    self.live.insert("end", text.strip())
                    self.found.delete("1.0", "end")
                    self.found.insert("end", "\n".join(self._fmt(l) for l in listings) or "(none)")
                self._set_status()
        except queue.Empty:
            pass
        if changed:
            self.refresh_all()
        self.after(500, self.poll)

    def _fmt(self, l):
        price = ap.copper_to_str(l["price"]) if l["price"] is not None else "no price"
        extra = (" per stack" if l["per_stack"] else "") + (f"  x{l['qty']}" if l["qty"] else "")
        unit = f"  (= {ap.copper_to_str(l['unit'])} each)" if l["unit"] and l["unit"] != l["price"] else ""
        cat, sub = self.catalog.category(l["item"])
        flag = "" if l["matched"] else "  [?name]"
        return f"{l['intent'].upper():8} {l['item']:<34} {cat + '/' + sub:<26} {price}{extra}{unit}   - {l['player']}{flag}"

    # ---- detail window
    def show_detail(self, item, per_stack, intent):
        rows = self.con.execute(
            """SELECT last_seen, intent, player, price, qty, per_stack, unit, sightings, raw FROM listings
               WHERE server=? AND item=? AND per_stack=? AND intent=? ORDER BY last_seen DESC LIMIT 500""",
            (self.cfg["server"], item, per_stack, intent)).fetchall()
        cat, sub = self.catalog.category(item)
        win = self._toplevel(f"{item} - {self.cfg['server']}", "980x480")
        f = ttk.Frame(win, padding=14)
        f.pack(fill="both", expand=True)
        hd = ttk.Frame(f)
        hd.pack(fill="x")
        tk.Frame(hd, bg=CAT_COLORS.get(cat, ACCENT), width=6, height=40).pack(side="left", padx=(0, 10))
        tb = ttk.Frame(hd)
        tb.pack(side="left")
        link = tk.Label(tb, text=item, bg=BG, fg="#6aa8f0", cursor="hand2", font=(FONT, 15, "bold", "underline"))
        link.pack(anchor="w")
        link.bind("<Button-1>", lambda e: self.open_wiki(item))
        what = "wanted" if intent == "buy" else "for sale"
        ttk.Label(tb, text=f"{cat} / {sub}  |  {'per stack' if per_stack else 'each'}  |  {len(rows)} posts {what}",
                  style="Muted.TLabel").pack(anchor="w")
        refp = self.ref_price(item, per_stack, intent)
        r = self.ref.get(item.lower())
        if refp and r:
            rs, mult = r[intent], (r.get("stack") or 1) if per_stack else 1
            rng = (f"  (30 days: {fmt_ref(rs['low30'] * mult)} - {fmt_ref(rs['high30'] * mult)}, {rs['n30']} posts)"
                   if rs.get("low30") is not None else "")
            ttk.Label(tb, text=f"Trem on MnMdb: {fmt_ref(refp)} {'per stack' if per_stack else 'each'} 10-day average{rng}",
                      style="Muted.TLabel").pack(anchor="w")
        frame, tv = make_tree(f, [("when", "When", 145, "w"), ("player", "Buyer" if intent == "buy" else "Seller", 120, "w"),
                                  ("price", "Price", 120, "e"), ("each", "Each", 80, "e"),
                                  ("seen", "Times seen", 95, "e"), ("raw", "Original post", 400, "w")])
        frame.pack(fill="both", expand=True, pady=10)
        for i, (seen, _intent, player, price, qty, stk, unit, sightings, raw) in enumerate(rows):
            p = ap.copper_to_str(price) if price is not None else "no price"
            if stk:
                p += " /stack"
            elif qty:
                p += f" x{qty}"
            tv.insert("", "end", values=(datetime.fromtimestamp(seen).strftime("%b %d %I:%M %p"), player, p,
                                         fmt_c(unit), sightings, raw), tags=["odd"] if i % 2 else [])
        btns = ttk.Frame(f)
        btns.pack(fill="x")
        ttk.Button(btns, text="Open wiki page", style="Accent.TButton", command=lambda: self.open_wiki(item)).pack(side="left")
        ttk.Button(btns, text="Delete these posts", command=lambda: self.delete_item(item, per_stack, intent, win)).pack(side="right")

    def delete_item(self, item, per_stack, intent, win):
        if messagebox.askyesno(APP_NAME, f"Delete all saved posts for '{item}'?", parent=win):
            self.con.execute("DELETE FROM listings WHERE server=? AND item=? AND per_stack=? AND intent=?",
                             (self.cfg["server"], item, per_stack, intent))
            self.con.commit()
            win.destroy()
            self.refresh_all()

    def export_csv(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"auctions-{self.cfg['server']}.csv",
                                            filetypes=[("CSV", "*.csv")])
        if not path:
            return
        rows = self.con.execute("""SELECT server, datetime(last_seen,'unixepoch','localtime'), intent, player, item,
                                   price, unit, qty, per_stack, sightings, raw FROM listings ORDER BY last_seen DESC""")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["server", "last_seen", "intent", "player", "item", "category", "type", "price_copper",
                        "each_copper", "qty", "per_stack", "times_seen", "raw"])
            for r in rows:
                cat, sub = self.catalog.category(r[4])
                w.writerow([*r[:5], cat, sub, *r[5:]])
        messagebox.showinfo(APP_NAME, f"Saved to\n{path}")

    def settings(self):
        win = self._toplevel("Settings")
        win.resizable(False, False)
        f = ttk.Frame(win, padding=16)
        f.pack()
        ttk.Label(f, text="tesseract.exe").grid(row=0, column=0, sticky="w")
        tvar = tk.StringVar(value=find_tesseract(self.cfg) or "")
        ttk.Entry(f, textvariable=tvar, width=48).grid(row=0, column=1, padx=6)
        ttk.Button(f, text="Browse", command=lambda: tvar.set(filedialog.askopenfilename(
            filetypes=[("tesseract.exe", "tesseract*.exe"), ("All", "*.*")]) or tvar.get())).grid(row=0, column=2)
        ttk.Label(f, text="Upscale (1-4)").grid(row=1, column=0, sticky="w", pady=10)
        svar = tk.IntVar(value=self.cfg["scale"])
        ttk.Spinbox(f, from_=1, to=4, width=4, textvariable=svar).grid(row=1, column=1, sticky="w", padx=6)
        thvar = tk.BooleanVar(value=self.cfg["threshold"])
        ttk.Checkbutton(f, text="Black/white filter (turn off if Test capture reads garbage)",
                        variable=thvar).grid(row=2, column=0, columnspan=3, sticky="w")
        autovar = tk.BooleanVar(value=self.cfg.get("mnmdb_auto", True))
        ttk.Checkbutton(f, text="Download Trem prices from MnMdb automatically (every 6 hours)",
                        variable=autovar).grid(row=10, column=0, columnspan=3, sticky="w", pady=(10, 0))
        updvar = tk.BooleanVar(value=self.cfg.get("check_updates", True))
        ttk.Checkbutton(f, text="Tell me when a new version is out", variable=updvar).grid(
            row=11, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Separator(f).grid(row=3, column=0, columnspan=3, sticky="ew", pady=(16, 10))
        ttk.Label(f, text="Database location").grid(row=4, column=0, sticky="w")
        self.db_lbl = ttk.Label(f, text=self.db_path + ("   (temporary)" if self.db_temp else ""),
                                style="Muted.TLabel", wraplength=420)
        self.db_lbl.grid(row=4, column=1, sticky="w", padx=6)
        dbb = ttk.Frame(f)
        dbb.grid(row=5, column=1, columnspan=2, sticky="w", padx=6, pady=(6, 0))
        ttk.Button(dbb, text="Choose folder...", command=lambda: self.change_db_location(win)).pack(side="left")
        ttk.Button(dbb, text="Use default", command=lambda: self.change_db_location(win, default=True)).pack(side="left", padx=8)
        ttk.Label(f, text="Pick a folder on your SD card or USB drive to keep your price history there.",
                  style="Muted.TLabel").grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(f, text=f"Version {APP_VERSION}", style="Muted.TLabel").grid(row=9, column=0, sticky="w", pady=(14, 0))
        ttk.Separator(f).grid(row=7, column=0, columnspan=3, sticky="ew", pady=(16, 10))
        ttk.Label(f, text="Wiki address").grid(row=8, column=0, sticky="w")
        wvar = tk.StringVar(value=self.cfg.get("wiki") or DEFAULT_CONFIG["wiki"])
        ttk.Entry(f, textvariable=wvar, width=48).grid(row=8, column=1, padx=6)
        ttk.Button(f, text="Reset", command=lambda: wvar.set(DEFAULT_CONFIG["wiki"])).grid(row=8, column=2)

        def save():
            self.cfg["tesseract"] = tvar.get().strip()
            self.cfg["scale"] = max(1, min(4, int(svar.get())))
            self.cfg["threshold"] = bool(thvar.get())
            self.cfg["mnmdb_auto"] = bool(autovar.get())
            self.cfg["check_updates"] = bool(updvar.get())
            self.cfg["wiki"] = wvar.get().strip() or DEFAULT_CONFIG["wiki"]
            save_config(self.cfg)
            t = find_tesseract(self.cfg)
            if t:
                pytesseract.pytesseract.tesseract_cmd = t
            win.destroy()
        ttk.Button(f, text="Save", style="Accent.TButton", command=save).grid(row=12, column=2, pady=(14, 0), sticky="e")

    # ---- MnMdb reference prices
    def load_mnmdb_cache(self):
        data = mnmdb.load_cache(MNMDB_CACHE)
        if data:
            try:
                self.ref = mnmdb.build_stats(data)
                self.ref_time = mnmdb.generated_at(data) or os.path.getmtime(MNMDB_CACHE)
            except Exception:
                self.ref, self.ref_time = {}, None

    def ref_price(self, item, per_stack, intent="sell"):
        """Trem's 10-day average from MnMdb in the same basis as the row (each, or per stack)."""
        r = self.ref.get(str(item).lower())
        if not r:
            return None
        rs = r["buy" if intent == "buy" else "sell"]
        p = rs["avg10"] if rs["avg10"] is not None else rs["median30"]
        if p is None:
            return None
        if per_stack:
            return p * r["stack"] if r.get("stack") else None
        return p

    def ref_few(self, item, intent="sell"):
        r = self.ref.get(str(item).lower())
        if not r:
            return False
        rs = r["buy" if intent == "buy" else "sell"]
        return (rs["n10"] or rs["n30"] or 0) < 3

    def update_mnmdb(self, manual=False):
        if self.ref_busy:
            return
        self.ref_busy = True
        self.compare.render()
        self.compare.upd_btn.state(["disabled"])

        def work():
            try:
                data = mnmdb.download(MNMDB_CACHE)
                self.q.put(("mnmdb", data, manual, 0))
            except Exception as e:
                self.q.put(("mnmdb", None, (manual, str(e)), 0))
        threading.Thread(target=work, daemon=True).start()

    def mnmdb_done(self, data, info):
        self.ref_busy = False
        self.compare.upd_btn.state(["!disabled"])
        if data:
            self.ref = mnmdb.build_stats(data)
            self.ref_time = mnmdb.generated_at(data) or time.time()
            self.refresh_all()
            if info is True:
                messagebox.showinfo(APP_NAME, f"MnMdb prices updated: {len(self.ref):,} items on Trem.")
        else:
            manual, err = info
            self.compare.render()
            if manual:
                messagebox.showerror(APP_NAME, f"{err}\n\nCheck your internet connection and try again.")

    def auto_mnmdb(self):
        if self.cfg.get("mnmdb_auto", True):
            age = mnmdb.cache_age_hours(MNMDB_CACHE)
            if age is None or age > mnmdb.MAX_AGE_HOURS:
                self.update_mnmdb()
        self.after(30 * 60 * 1000, self.auto_mnmdb)

    # ---- watchlist
    def add_watch(self, item="", side="sell", per_stack=False):
        WatchDialog(self, item=item, side=side, per_stack=per_stack)

    def stack_size(self, item, listing=None):
        r = self.ref.get(str(item).lower())
        if r and r.get("stack"):
            return r["stack"]
        if listing and listing.get("per_stack") and listing.get("qty"):
            return listing["qty"]
        return None

    def check_watches(self, listings):
        rules = [r for r in self.cfg["watchlist"] if r.get("on", True)]
        if not rules or not listings:
            return
        fired = False
        for l in listings:
            if not l.get("is_new"):
                continue
            for r in rules:
                if l["intent"] != r["side"] or not watch_matches(r, l["item"]):
                    continue
                note = self._price_check(r, l)
                if note is False:
                    continue
                self._fire(r, l, note)
                fired = True
                break  # one alert per post even if several watches match
        if fired:
            save_config(self.cfg)
            self.watch.render()

    def _price_check(self, rule, l):
        """True/'' = alert, a string = alert with a note, False = price outside the limit."""
        limit = rule.get("limit")
        price = l["price"] if l["per_stack"] else (l["unit"] or l["price"])
        if limit is None:
            return "" if price is not None else "no price listed"
        if price is None:
            return "no price listed"
        want_stack = rule.get("per") == "stack"
        if bool(l["per_stack"]) != want_stack:
            size = self.stack_size(l["item"], l)
            if not size:
                return "priced per " + ("stack" if l["per_stack"] else "item") + " - check it"
            price = price / size if l["per_stack"] else price * size
        ok = price <= limit if rule["side"] == "sell" else price >= limit
        return "" if ok else False

    def _fire(self, rule, l, note):
        now = time.time()
        rule["hits"] = rule.get("hits", 0) + 1
        rule["last"] = now
        self.con.execute("""INSERT INTO alerts (server, item, player, intent, price, per_stack, note, raw, at)
                            VALUES (?,?,?,?,?,?,?,?,?)""", (self.cfg["server"], l["item"], l["player"], l["intent"],
                         l["price"], int(l["per_stack"]), note, l["raw"], now))
        self.con.commit()
        selling = l["intent"] == "sell"
        price = (ap.copper_to_str(l["price"]) + (" per stack" if l["per_stack"] else "")) if l["price"] is not None \
            else "no price listed"
        title = f"{'🔔 For sale' if selling else '🔔 Wanted'}: {l['item']}"
        line1 = f"{price}  -  {l['player']}"
        line2 = note or (f"Your limit: {watch_label(rule)}" if rule.get("limit") is not None else "Any price")
        self.notify(title, line1, line2, CAT_COLORS.get(self.catalog.category(l["item"])[0], ACCENT),
                    lambda: self.show_detail(l["item"], int(bool(l["per_stack"])), l["intent"]))

    def notify(self, title, line1, line2, color, on_open):
        if self.cfg.get("alert_popup", True):
            while len(self.toasts) >= 4:
                self.toasts[0].close()
            for i, t in enumerate(self.toasts):  # restack the ones still showing
                t.place_at(i)
            self.toasts.append(Toast(self, title, line1, line2, color, on_open, len(self.toasts)))
        if self.cfg.get("alert_sound", True):
            try:
                import winsound
                winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
            except Exception:
                self.bell()
        if self.cfg.get("alert_flash", True) and sys.platform == "win32":
            try:
                class FLASHWINFO(ctypes.Structure):
                    _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p), ("dwFlags", ctypes.c_uint),
                                ("uCount", ctypes.c_uint), ("dwTimeout", ctypes.c_uint)]
                hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
                info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x3 | 0xC, 0, 0)  # flash until focused
                ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
            except Exception:
                pass

    # ---- update check (GitHub releases)
    def check_for_update(self):
        def work():
            try:
                req = urllib.request.Request(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
                                             headers={"User-Agent": "MnM-Auction-Watcher",
                                                      "Accept": "application/vnd.github+json"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    rel = json.loads(r.read())
                tag = str(rel.get("tag_name", "")).lstrip("v")
                ver = lambda v: tuple(int(x) for x in re.findall(r"\d+", v)[:3])
                if tag and ver(tag) > ver(APP_VERSION):
                    self.q.put(("update", tag, rel.get("html_url"), 0))
            except Exception:
                pass  # offline or no releases yet: stay quiet
        threading.Thread(target=work, daemon=True).start()

    def show_update_banner(self, tag, url):
        for w in self.banner.winfo_children():
            w.destroy()
        tk.Label(self.banner, text=f"Version {tag} is available (you have {APP_VERSION}).", bg="#1d3a5c", fg=TEXT,
                 font=(FONT, 10, "bold")).pack(side="left", padx=12, pady=8)
        tk.Label(self.banner, text="Unzip it to its own folder - your data carries over.", bg="#1d3a5c",
                 fg=TEXT2, font=(FONT, 10)).pack(side="left")
        ttk.Button(self.banner, text="Dismiss", command=self.banner.pack_forget).pack(side="right", padx=(6, 10), pady=4)
        ttk.Button(self.banner, text="Download", style="Accent.TButton",
                   command=lambda: webbrowser.open(url)).pack(side="right", pady=4)
        self.banner.pack(fill="x", padx=16, pady=(0, 10), before=self.nb)

    def open_wiki(self, item):
        webbrowser.open(wiki_url(self.cfg.get("wiki"), item))

    # ---- database location
    @staticmethod
    def short_path(p):
        return p if len(p) <= 48 else p[:20] + "..." + p[-25:]

    @staticmethod
    def folder_writable(folder):
        try:
            probe = os.path.join(folder, ".mnm_write_test")
            with open(probe, "w") as fh:
                fh.write("ok")
            os.remove(probe)
            return True
        except OSError:
            return False

    def open_db_location(self):
        """Use the chosen folder; if it's missing (SD card not inserted), let the user retry or fall back."""
        folder = self.cfg.get("db_folder") or ""
        while folder and not (os.path.isdir(folder) and self.folder_writable(folder)):
            again = messagebox.askretrycancel(
                APP_NAME, f"Can't reach your database folder:\n{folder}\n\nIf it's on an SD card or USB drive, "
                "plug it in and click Retry.\n\nCancel opens a temporary database in the default folder for "
                "this session only (your chosen folder stays saved).")
            if not again:
                self.db_temp = True
                return DB_PATH
        return db_file(self.cfg)

    def change_db_location(self, settings_win, default=False):
        if default:
            folder = ""
        else:
            folder = filedialog.askdirectory(parent=settings_win, title="Choose where to keep the database",
                                             initialdir=self.cfg.get("db_folder") or os.path.expanduser("~"))
            if not folder:
                return
            folder = os.path.normpath(folder)
            if not self.folder_writable(folder):
                messagebox.showerror(APP_NAME, f"Can't save files in:\n{folder}\n\nIf it's an SD card, check it "
                                     "isn't write-protected (the little lock switch on the side).", parent=settings_win)
                return
        new_path = db_file({"db_folder": folder})
        if os.path.normcase(os.path.abspath(new_path)) == os.path.normcase(os.path.abspath(self.db_path)):
            return
        copy = False
        if os.path.exists(new_path):
            if not messagebox.askyesno(APP_NAME, f"There's already a database at:\n{new_path}\n\nSwitch to it? "
                                       "(Your current data stays where it is.)", parent=settings_win):
                return
        else:
            ans = messagebox.askyesnocancel(APP_NAME, f"Copy your current price history to:\n{new_path}\n\n"
                                            "Yes = copy it over   No = start fresh there   Cancel = keep things as they are",
                                            parent=settings_win)
            if ans is None:
                return
            copy = ans
        was_watching = self.scanner is not None
        if was_watching:
            self.toggle()
        try:
            if copy:  # sqlite's backup API makes a clean copy even mid-use
                dst = sqlite3.connect(new_path)
                self.con.backup(dst)
                dst.close()
            self.con.close()
            self.con = db_connect(new_path)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"Couldn't switch the database:\n{e}", parent=settings_win)
            self.con = db_connect(self.db_path)
            return
        self.db_path, self.db_temp = new_path, False
        self.cfg["db_folder"] = folder
        save_config(self.cfg)
        self.db_lbl.config(text=new_path)
        self.refresh_all()
        self._set_status()
        if was_watching:
            self.toggle()
        note = "\n\nThe old copy was left in place as a backup." if copy else ""
        messagebox.showinfo(APP_NAME, f"Now saving to:\n{new_path}{note}", parent=settings_win)

    def on_close(self):
        if self.scanner:
            self.scanner.stop()
        self.con.close()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
