"""Citation verifier: the system's guard against fabricated citations.

Every citation proposed by the language model is checked against the actual files:
  * PDF citations  -> the quote must appear on the cited page (exact after normalisation,
                      or a near-exact fuzzy match). If it appears on another page, the page is
                      corrected. Otherwise the citation is rejected.
  * Table citations -> the cited value must appear in the cited row; if not, the row is
                      searched for and corrected; otherwise rejected.
  * Code/text       -> the quote must appear on (or next to) the cited line.

A citation that cannot be verified never reaches the dossier.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import pandas as pd
from rapidfuzz import fuzz

from .ingest import Paper

FUZZY_THRESHOLD = 93
NUM = re.compile(r"\d+(?:\.\d+)?")
TRANSLATE = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
                           "“": '"', "”": '"', "‘": "'", "’": "'", "×": "x", "·": ".",
                           "­": "", "±": "+-"})


def norm(text: str) -> str:
    """Lower-case, unify symbols and remove ALL whitespace (PDF text often has stray spaces)."""
    text = unicodedata.normalize("NFKC", str(text)).translate(TRANSLATE).lower()
    text = re.sub(r"-\s*\n\s*", "", text)          # hyphenation at line breaks
    return re.sub(r"\s+", "", text)


def _as_float(x):
    try:
        s = str(x).strip().replace(",", "").replace("%", "")
        return float(s)
    except (TypeError, ValueError):
        return None


def values_match(a, b, rel_tol=1e-3) -> bool:
    fa, fb = _as_float(a), _as_float(b)
    if fa is not None and fb is not None:
        return abs(fa - fb) <= max(rel_tol * max(abs(fa), abs(fb)), 1e-9)
    return norm(a) == norm(b) or (len(norm(b)) >= 3 and norm(b) in norm(a))


# ---------------------------------------------------------------------------
def _resolve_file(paper: Paper, file: str | None) -> str | None:
    if not file:
        return None
    file = file.strip().lstrip("./")
    if file.startswith(paper.paper_id + "/"):
        file = file[len(paper.paper_id) + 1:]
    if file in paper.files:
        return file
    matches = [f for f in paper.files if Path(f).name == Path(file).name]
    return matches[0] if len(matches) == 1 else None


def _find_in_pdf(paper: Paper, file: str, quote: str, page: int | None):
    q = norm(quote)
    if len(q) < 12:
        return None, "quote too short to verify"
    pages = [p for p in paper.pages if p.file == file]
    ordered = sorted(pages, key=lambda p: (p.page != page, p.page))
    for p in ordered:                       # 1) exact
        if q in norm(p.text):
            return p.page, "exact"
    nums = set(NUM.findall(q))
    for p in ordered:                       # 2) near-exact, but every number must match exactly
        page_norm = norm(p.text)
        if fuzz.partial_ratio(q, page_norm) >= FUZZY_THRESHOLD and nums <= set(NUM.findall(page_norm)):
            return p.page, "fuzzy"
    return None, "quote not found in file"


@lru_cache(maxsize=256)
def _load_table(path: str, sheet: str | None) -> pd.DataFrame:
    p = Path(path)
    ext = p.suffix.lower()
    if ext in {".csv", ".tsv", ".tab"}:
        return pd.read_csv(p, header=None, dtype=str, keep_default_na=False, engine="python", on_bad_lines="skip",
                           sep="," if ext == ".csv" else "\t")
    if ext in {".rda", ".rdata", ".rds"}:
        import pyreadr
        objs = pyreadr.read_r(str(p))
        df = objs[sheet] if sheet in objs else next(iter(objs.values()))
        df = df.astype(str)
        return pd.concat([pd.DataFrame([df.columns.tolist()], columns=df.columns), df], ignore_index=True)
    xl = pd.ExcelFile(p)
    name = sheet if sheet in xl.sheet_names else xl.sheet_names[0]
    return xl.parse(name, header=None, dtype=str).fillna("")


def _verify_table(paper: Paper, c: dict, file: str) -> dict:
    sheet = c.get("sheet")
    try:
        df = _load_table(str(paper.root / file), sheet)
    except Exception as exc:
        return {**c, "status": "rejected", "reason": f"table unreadable: {exc}"[:200]}
    value = c.get("value") or c.get("quote")
    row = c.get("row")
    if value in (None, ""):
        if isinstance(row, int) and 1 <= row <= len(df):
            return {**c, "file": file, "status": "verified", "reason": "location exists"}
        return {**c, "status": "rejected", "reason": "no value and no valid row"}

    def row_has(i):
        return any(values_match(cell, value) for cell in df.iloc[i].tolist())

    if isinstance(row, int) and 1 <= row <= len(df) and row_has(row - 1):
        return {**c, "file": file, "status": "verified", "reason": "value found in cited row"}
    hits = [i + 1 for i in range(len(df)) if row_has(i)]
    if hits:
        return {**c, "file": file, "row": hits[0], "status": "corrected",
                "reason": f"value found in row {hits[0]} (cited row {row})"}
    return {**c, "status": "rejected", "reason": "value not found in table"}


def _verify_text(paper: Paper, c: dict, file: str) -> dict:
    tf = next((t for t in paper.texts if t.file == file), None)
    quote, line = c.get("quote", ""), c.get("line")
    if tf is None or not quote:
        return {**c, "status": "rejected", "reason": "file not readable as text or empty quote"}
    q = norm(quote)
    candidates = list(range(len(tf.lines)))
    if isinstance(line, int):
        candidates.sort(key=lambda i: abs(i + 1 - line))
    for i in candidates:
        window = norm(" ".join(tf.lines[i:i + 3]))
        if q and q in window:
            status = "verified" if isinstance(line, int) and abs(i + 1 - line) <= 2 else "corrected"
            return {**c, "file": file, "line": i + 1, "status": status, "reason": "quote found"}
    return {**c, "status": "rejected", "reason": "quote not found in file"}


def verify(paper: Paper, citation: dict) -> dict:
    """Return the citation with status 'verified' | 'corrected' | 'rejected' and a locator string."""
    file = _resolve_file(paper, citation.get("file"))
    if file is None:
        out = {**citation, "status": "rejected", "reason": "file does not exist in this paper folder"}
        out["locator"] = locator(paper.paper_id, out)
        return out
    ext = Path(file).suffix.lower()
    if ext == ".pdf":
        page, how = _find_in_pdf(paper, file, citation.get("quote", ""), citation.get("page"))
        if page is None:
            out = {**citation, "status": "rejected", "reason": how}
        else:
            status = "verified" if page == citation.get("page") else "corrected"
            out = {**citation, "file": file, "page": page, "status": status, "reason": how}
    elif ext in {".csv", ".tsv", ".tab", ".xlsx", ".xls", ".xlsm", ".rda", ".rdata", ".rds"}:
        out = _verify_table(paper, citation, file)
    else:
        out = _verify_text(paper, citation, file)
    out["locator"] = locator(paper.paper_id, out)
    return out


def locator(paper_id: str, c: dict) -> str:
    base = f"{paper_id}/{c.get('file')}"
    if c.get("page"):
        return f"{base}, p. {c['page']}"
    if c.get("row"):
        sheet = f" [sheet '{c['sheet']}']" if c.get("sheet") else ""
        col = f", column '{c['column']}'" if c.get("column") else ""
        return f"{base}{sheet}, row {c['row']}{col}"
    if c.get("line"):
        return f"{base}, line {c['line']}"
    return base


def verify_all(paper: Paper, citations: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split into (kept, rejected)."""
    kept, rejected = [], []
    for c in citations or []:
        if not isinstance(c, dict):
            continue
        v = verify(paper, c)
        (rejected if v["status"] == "rejected" else kept).append(v)
    return kept, rejected
