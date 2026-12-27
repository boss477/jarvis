"""Long-term personal and visual memory, local SQLite only (phase 4).

PersonalMemory keeps what the user explicitly asks Ultron to remember ("remember
that my sister is Aisha", "remember I prefer aisle seats") and returns the most
relevant items for each turn. Nothing is learned silently from the screen.

ScreenMemory is an opt-in (SCREEN_MEMORY=1) searchable timeline of screen
moments: a small thumbnail, the foreground app, the window title and the names
of visible controls, recorded when the screen meaningfully changes. It answers
"when did I see the invoice from Acme?" or "what was I doing at 3 pm?". It skips
private windows (password managers, incognito/private browsing, anything listed
in SCREEN_MEMORY_EXCLUDE), keeps SCREEN_MEMORY_DAYS days (default 7) and can be
wiped by voice ("forget my screen history") or by deleting its folder.

Everything stays on this PC. Screen text in memory is untrusted data.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

STATE = Path(__file__).resolve().parents[2] / "agent-state"  # project root, beside tasks.jsonl
SECRET = re.compile(r"\b(password|passcode|passphrase|pin code|pin number|otp|one[- ]time code|"
                    r"cvv|cvc|security code|card number|seed phrase|recovery phrase|api key|token)\b"
                    r"|\b(?:\d[ -]?){12,19}\b", re.I)
_TOKEN = re.compile(r"[\w']+", re.U)
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "is", "are", "was",
         "my", "me", "i", "you", "it", "that", "this", "what", "when", "did", "do", "about",
         "remember", "know", "see", "saw", "with", "where", "who"}


def _fts_available(conn) -> bool:
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS _fts_probe USING fts5(x)")
        conn.execute("DROP TABLE _fts_probe")
        return True
    except sqlite3.OperationalError:
        return False


def _terms(query: str) -> list[str]:
    words = [w.lower() for w in _TOKEN.findall(query or "")]
    keep = [w for w in words if w not in _STOP and len(w) > 1]
    return keep or [w for w in words if len(w) > 1]


def _match_expr(terms: list[str]) -> str:
    return " OR ".join('"' + t.replace('"', "") + '"*' for t in terms)


class _Db:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=5)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.fts = _fts_available(self.conn)

    def close(self):
        with self._lock:
            self.conn.close()


class PersonalMemory(_Db):
    def __init__(self, path: str | Path | None = None):
        super().__init__(Path(path or os.getenv("MEMORY_DB") or STATE / "memory.db"))
        with self._lock, self.conn:
            self.conn.execute("""CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY, text TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'fact',
                source TEXT NOT NULL DEFAULT 'user', created_at REAL NOT NULL,
                used_at REAL, uses INTEGER NOT NULL DEFAULT 0)""")
            self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS memories_text ON memories(lower(text))")
            if self.fts:
                self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5("
                                  "text, content='memories', content_rowid='id')")
                self.conn.executescript("""
                    CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                      INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text); END;
                    CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                      INSERT INTO memories_fts(memories_fts, rowid, text) VALUES('delete', old.id, old.text); END;
                    CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
                      INSERT INTO memories_fts(memories_fts, rowid, text) VALUES('delete', old.id, old.text);
                      INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text); END;""")

    def remember(self, text: str, *, kind: str = "fact", source: str = "user") -> dict:
        text = re.sub(r"\s+", " ", (text or "").strip()).strip(" .")
        if not text:
            raise ValueError("Nothing to remember")
        if len(text) > 500:
            raise ValueError("Keep a memory under 500 characters")
        if SECRET.search(text):
            raise ValueError("I don't store passwords, codes or card numbers")
        now = time.time()
        with self._lock, self.conn:
            row = self.conn.execute("SELECT id FROM memories WHERE lower(text)=lower(?)", (text,)).fetchone()
            if row:
                self.conn.execute("UPDATE memories SET used_at=?, kind=? WHERE id=?", (now, kind, row["id"]))
                mid = row["id"]
            else:
                mid = self.conn.execute("INSERT INTO memories(text, kind, source, created_at) VALUES (?,?,?,?)",
                                        (text, kind, source, now)).lastrowid
        return {"id": mid, "text": text, "kind": kind, "source": source}

    def search(self, query: str, limit: int = 5, *, touch: bool = True) -> list[dict]:
        terms = _terms(query)
        if not terms:
            return []
        with self._lock:
            if self.fts:
                rows = self.conn.execute(
                    "SELECT m.*, bm25(memories_fts) AS score FROM memories_fts JOIN memories m "
                    "ON m.id = memories_fts.rowid WHERE memories_fts MATCH ? "
                    "ORDER BY score LIMIT ?", (_match_expr(terms), limit * 3)).fetchall()
            else:
                clause = " OR ".join("lower(text) LIKE ?" for _ in terms)
                rows = self.conn.execute(f"SELECT *, 0 AS score FROM memories WHERE {clause} "
                                         "ORDER BY created_at DESC LIMIT ?",
                                         [f"%{t}%" for t in terms] + [limit * 3]).fetchall()
            now = time.time()

            def rank(row):
                age_days = (now - (row["used_at"] or row["created_at"])) / 86400
                return row["score"] + min(age_days, 365) * 0.01 - min(row["uses"], 20) * 0.02

            items = sorted(rows, key=rank)[:limit]
            if touch and items:
                with self.conn:
                    self.conn.executemany("UPDATE memories SET used_at=?, uses=uses+1 WHERE id=?",
                                          [(now, r["id"]) for r in items])
            return [{"id": r["id"], "text": r["text"], "kind": r["kind"]} for r in items]

    def recent(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self.conn.execute("SELECT id, text, kind FROM memories ORDER BY created_at DESC LIMIT ?",
                                     (limit,)).fetchall()
        return [dict(r) for r in rows]

    def forget(self, query: str) -> int:
        """Delete memories containing every word of the query. Returns the count."""
        terms = _terms(query)
        if not terms:
            return 0
        with self._lock, self.conn:
            clause = " AND ".join("lower(text) LIKE ?" for _ in terms)
            cur = self.conn.execute(f"DELETE FROM memories WHERE {clause}", [f"%{t}%" for t in terms])
            return cur.rowcount

    def forget_all(self) -> int:
        with self._lock, self.conn:
            return self.conn.execute("DELETE FROM memories").rowcount

    def import_jsonl(self, path: str | Path) -> int:
        """One-time import of the older memory.jsonl (owner-scope user facts only)."""
        path = Path(path)
        if not path.exists():
            return 0
        count = 0
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get("scope", "owner") != "owner" or item.get("source", "user") != "user":
                continue
            try:
                self.remember(item.get("text", ""), kind=item.get("kind", "fact"))
                count += 1
            except ValueError:
                continue
        return count

    def context(self, query: str, limit: int = 5) -> str:
        items = self.search(query, limit)
        if not items:
            return ""
        return "Things the user asked you to remember (use when relevant):\n" + "\n".join(
            f"- {i['text']}" for i in items)


@dataclass
class Moment:
    id: int
    at: float
    app: str
    title: str
    text: str
    thumb: str

    def when(self) -> str:
        dt = datetime.fromtimestamp(self.at)
        today = datetime.now().date()
        day = "today" if dt.date() == today else "yesterday" if dt.date() == today - timedelta(days=1) \
            else dt.strftime("%A %d %B")
        return f"{day} at {dt:%H:%M}"

    def describe(self) -> str:
        return f"{self.when()} in {self.app or 'an app'}" + (f" ({self.title[:80]})" if self.title else "")


DEFAULT_EXCLUDE = ("1password", "bitwarden", "keepass", "lastpass", "dashlane", "keeper",
                   "credential", "inprivate", "incognito", "private browsing", "password",
                   "windows security", "lockapp")


class ScreenMemory(_Db):
    def __init__(self, folder: str | Path | None = None, *, days: float | None = None,
                 max_moments: int = 20000, exclude: tuple[str, ...] | None = None):
        folder = Path(folder or os.getenv("SCREEN_MEMORY_DIR") or STATE / "screen-memory")
        super().__init__(folder / "moments.db")
        self.folder = folder
        self.thumbs = folder / "thumbs"
        self.thumbs.mkdir(parents=True, exist_ok=True)
        self.days = days if days is not None else float(os.getenv("SCREEN_MEMORY_DAYS", "7"))
        self.max_moments = max_moments
        extra = tuple(x.strip().lower() for x in os.getenv("SCREEN_MEMORY_EXCLUDE", "").split(",") if x.strip())
        self.exclude = tuple(exclude if exclude is not None else DEFAULT_EXCLUDE) + extra
        self._last: tuple | None = None
        with self._lock, self.conn:
            self.conn.execute("""CREATE TABLE IF NOT EXISTS moments (
                id INTEGER PRIMARY KEY, at REAL NOT NULL, app TEXT, title TEXT, text TEXT, thumb TEXT)""")
            self.conn.execute("CREATE INDEX IF NOT EXISTS moments_at ON moments(at)")
            if self.fts:
                self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS moments_fts USING fts5("
                                  "app, title, text, content='moments', content_rowid='id')")
                self.conn.executescript("""
                    CREATE TRIGGER IF NOT EXISTS moments_ai AFTER INSERT ON moments BEGIN
                      INSERT INTO moments_fts(rowid, app, title, text) VALUES (new.id, new.app, new.title, new.text); END;
                    CREATE TRIGGER IF NOT EXISTS moments_ad AFTER DELETE ON moments BEGIN
                      INSERT INTO moments_fts(moments_fts, rowid, app, title, text)
                      VALUES('delete', old.id, old.app, old.title, old.text); END;""")

    def excluded(self, app: str, title: str) -> bool:
        hay = f"{app} {title}".lower()
        return any(x in hay for x in self.exclude)

    def record(self, at: float, image_url: str | None, app: str = "", title: str = "",
               text: str = "", *, min_gap: float = 60.0) -> int | None:
        """Store one moment; returns its id, or None when skipped."""
        app, title = (app or "").strip().lower(), (title or "").strip()
        if self.excluded(app, title) or SECRET.search(title):
            return None
        text = re.sub(r"\s+", " ", text or "").strip()[:4000]
        key = (app, title, text[:500])
        if self._last and self._last[0] == key and at - self._last[1] < min_gap:
            return None
        thumb = ""
        if image_url and image_url.startswith("data:image"):
            thumb = self._save_thumb(at, image_url)
        with self._lock, self.conn:
            mid = self.conn.execute("INSERT INTO moments(at, app, title, text, thumb) VALUES (?,?,?,?,?)",
                                    (at, app, title, text, thumb)).lastrowid
        self._last = (key, at)
        self.prune()
        return mid

    def _save_thumb(self, at: float, url: str) -> str:
        try:
            from PIL import Image
            data = base64.b64decode(url.split(",", 1)[1])
            image = Image.open(io.BytesIO(data))
            image.thumbnail((480, 480))
            name = f"{int(at * 1000)}.jpg"
            image.convert("RGB").save(self.thumbs / name, format="JPEG", quality=55)
            return name
        except Exception as exc:
            logger.debug(f"[screen_memory] thumbnail skipped: {exc}")
            return ""

    def prune(self, now: float | None = None) -> int:
        now = now or time.time()
        cutoff = now - self.days * 86400
        with self._lock, self.conn:
            rows = self.conn.execute("SELECT id, thumb FROM moments WHERE at < ? OR id <= "
                                     "(SELECT COALESCE(MAX(id),0) - ? FROM moments)",
                                     (cutoff, self.max_moments)).fetchall()
            for row in rows:
                if row["thumb"]:
                    (self.thumbs / row["thumb"]).unlink(missing_ok=True)
            self.conn.executemany("DELETE FROM moments WHERE id=?", [(r["id"],) for r in rows])
        return len(rows)

    def _moment(self, row) -> Moment:
        return Moment(row["id"], row["at"], row["app"] or "", row["title"] or "", row["text"] or "",
                      row["thumb"] or "")

    def search(self, query: str, limit: int = 5, since: float | None = None) -> list[Moment]:
        terms = _terms(query)
        if not terms:
            return []
        since = since or 0
        with self._lock:
            if self.fts:
                rows = self.conn.execute(
                    "SELECT m.* FROM moments_fts JOIN moments m ON m.id = moments_fts.rowid "
                    "WHERE moments_fts MATCH ? AND m.at >= ? ORDER BY bm25(moments_fts), m.at DESC LIMIT ?",
                    (_match_expr(terms), since, limit)).fetchall()
            else:
                clause = " OR ".join("lower(app||' '||title||' '||text) LIKE ?" for _ in terms)
                rows = self.conn.execute(f"SELECT * FROM moments WHERE ({clause}) AND at >= ? "
                                         "ORDER BY at DESC LIMIT ?",
                                         [f"%{t}%" for t in terms] + [since, limit]).fetchall()
        return [self._moment(r) for r in rows]

    def near(self, at: float, window: float = 900) -> Moment | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM moments WHERE at BETWEEN ? AND ? "
                                    "ORDER BY abs(at - ?) LIMIT 1", (at - window, at + window, at)).fetchone()
        return self._moment(row) if row else None

    def image_url(self, moment: Moment) -> str | None:
        if not moment.thumb:
            return None
        path = self.thumbs / moment.thumb
        if not path.exists():
            return None
        return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()

    def forget_since(self, seconds: float) -> int:
        cutoff = time.time() - seconds
        with self._lock, self.conn:
            rows = self.conn.execute("SELECT id, thumb FROM moments WHERE at >= ?", (cutoff,)).fetchall()
            for row in rows:
                if row["thumb"]:
                    (self.thumbs / row["thumb"]).unlink(missing_ok=True)
            self.conn.executemany("DELETE FROM moments WHERE id=?", [(r["id"],) for r in rows])
        self._last = None
        return len(rows)

    def wipe(self) -> int:
        return self.forget_since(time.time() + 1)


class ScreenRecorder:
    """Persist meaningful screen changes from ScreenHistory into ScreenMemory."""

    def __init__(self, history, memory: ScreenMemory, *, interval: float | None = None,
                 foreground=None, elements=None, caption=None):
        from .perception import read_elements, read_foreground
        self.history = history
        self.memory = memory
        self.interval = interval or float(os.getenv("SCREEN_MEMORY_INTERVAL", "15"))
        self.foreground = foreground or read_foreground
        self.elements = elements or read_elements
        self.caption = caption      # optional async (image_url) -> str, e.g. a local vision model
        self.paused = False
        self._recorded = None

    async def tick(self) -> int | None:
        import asyncio
        frames = getattr(self.history, "frames", None)
        frame = frames[-1] if frames else None
        if self.paused or frame is None or frame is self._recorded:
            return None
        self._recorded = frame

        def read():
            try:
                app, title = self.foreground()
            except Exception:
                app, title = "", ""
            try:
                names = self.elements() if not self.memory.excluded(app, title) else []
            except Exception:
                names = []
            return app, title, names

        app, title, names = await asyncio.to_thread(read)
        if self.memory.excluded(app, title):
            return None
        text = ", ".join(names)
        if self.caption:
            try:
                text = (await self.caption(frame.url)).strip()[:400] + " | " + text
            except Exception:
                pass
        return await asyncio.to_thread(self.memory.record, frame.at, frame.url, app, title, text)

    async def run(self):
        import asyncio
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("screen memory tick failed")
            await asyncio.sleep(self.interval)


_AGO = re.compile(r"\b(\d+|an?|one|two|three|five|ten|fifteen|twenty|thirty)\s+(minute|min|hour)s?\s+ago\b", re.I)
_AT = re.compile(r"\b(?:(yesterday)\s+)?at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?:\s+(yesterday))?", re.I)
_WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "five": 5, "ten": 10, "fifteen": 15,
            "twenty": 20, "thirty": 30}


def parse_when(text: str, now: datetime | None = None) -> float | None:
    """'20 minutes ago', 'at 3 pm', 'yesterday at 14:30' -> timestamp."""
    now = now or datetime.now()
    m = _AGO.search(text)
    if m:
        n = _WORDNUM.get(m[1].lower()) or int(m[1])
        delta = timedelta(hours=n) if m[2].lower().startswith("hour") else timedelta(minutes=n)
        return (now - delta).timestamp()
    m = _AT.search(text)
    if m:
        hour, minute = int(m[2]), int(m[3] or 0)
        mer = (m[4] or "").lower().replace(".", "")
        if mer == "pm" and hour < 12:
            hour += 12
        if mer == "am" and hour == 12:
            hour = 0
        if not (0 <= hour < 24 and 0 <= minute < 60):
            return None
        hours = [hour] if mer or hour >= 12 else [hour, hour + 12]
        days_back = [1] if (m[1] or m[5]) else [0, 1]
        candidates = [now.replace(hour=h, minute=minute, second=0, microsecond=0) - timedelta(days=d)
                      for d in days_back for h in hours]
        past = [c for c in candidates if c <= now]
        if not past:
            return None
        target = max(past)
        return target.timestamp()
    return None
