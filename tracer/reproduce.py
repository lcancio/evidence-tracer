"""Reproduction: run the analysis checks written by the model and record what happened.

Each check is a short Python program. It runs in a separate process, with a time limit,
inside a scratch folder. It can read the paper folder through `load()` and must set `result`.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TIMEOUT_S = 90

HARNESS = r'''
import json, math, sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import numpy as np
import pandas as pd
DATA_DIR = Path(sys.argv[1])
CITED_DIR = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else None


def _path(file):
    """'cited/...' = resources the paper cites, downloaded for this review; anything else = the paper folder."""
    if str(file).startswith("cited/") and CITED_DIR is not None:
        return CITED_DIR / str(file)[len("cited/"):]
    return DATA_DIR / file

_NOTE_START = ("*", "†", "‡", "§", "¶", "#", "note", "notes", "source", "abbreviation", "abbreviations", "legend")


def _drop_notes(df):
    """Remove empty rows and footnote rows. A footnote row has a single non-empty text cell and either
    (a) sits in the block after the last real data row, (b) starts with a footnote marker or 'Note',
    (c) is an abbreviation legend such as 'NA: Not applicable', or (d) is a long sentence (> 40 characters).
    Original row labels are kept, so df.index still points to the right row of the file."""
    import re
    if not hasattr(df, "apply") or df.shape[1] < 2:
        return df

    def filled(vals):
        return [v for v in vals if not (v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == "")]

    counts = [len(filled(r)) for r in df.values.tolist()]
    last_data = max((i for i, n in enumerate(counts) if n >= 2), default=-1)
    keep = []
    for i, row in enumerate(df.values.tolist()):
        vals = filled(row)
        if not vals:
            keep.append(False)
            continue
        if len(vals) == 1 and isinstance(vals[0], str):
            t = vals[0].strip()
            tl = t.lower()
            wordy = " " in t                    # notes are phrases; IDs and gene symbols are single tokens
            note = wordy and (i > last_data or tl.startswith(_NOTE_START) or len(t) > 40
                              or re.match(r"^[A-Za-z0-9 .,/()+-]{1,15}:\s+\S", t) is not None)
            note = note or (t[:1] in "*†‡§¶" and len(t) > 1)
            keep.append(not note)
            continue
        keep.append(True)
    return df[keep]


def _drop_trailing_notes(df):
    """Raw mode (header=None): only remove the block of notes/blank rows AFTER the last data row,
    so the position of every earlier row (titles, headers, data) is unchanged."""
    if not hasattr(df, "values") or df.shape[1] < 2:
        return df
    rows = df.values.tolist()
    def filled(vals):
        return [v for v in vals if not (v is None or (isinstance(v, float) and math.isnan(v)) or str(v).strip() == "")]
    last_data = max((i for i, r in enumerate(rows) if len(filled(r)) >= 2), default=-1)
    end = len(rows)
    while end - 1 > last_data:
        vals = filled(rows[end - 1])
        if vals and not (len(vals) == 1 and isinstance(vals[0], str) and " " in vals[0].strip()):
            break   # a single token after the data (e.g. a gene list) is data: stop
        end -= 1
    return df.iloc[:end]


def load(file, sheet=None, header=0, clean=True, **kw):
    """Read a CSV/TSV/Excel sheet/R object from the paper folder. Default header=0 (first row = column
    names, like pandas). header=None keeps raw rows (spreadsheet row r is df.iloc[r-1]).
    With header set and clean=True, empty rows and footnote rows are removed automatically."""
    df = _load(file, sheet, header, **kw)
    if not clean:
        return df
    return _drop_notes(df) if header is not None else _drop_trailing_notes(df)


def _load(file, sheet=None, header=0, **kw):
    p = _path(file)
    ext = p.suffix.lower()
    if ext in (".csv", ".tsv", ".tab"):
        return pd.read_csv(p, header=header, sep="," if ext == ".csv" else "\t", **kw)
    if ext in (".rda", ".rdata", ".rds"):
        import pyreadr
        objs = pyreadr.read_r(str(p))
        return objs[sheet] if sheet else objs
    return pd.read_excel(p, sheet_name=sheet if sheet is not None else 0, header=header, **kw)

result = None
citations = []
__CODE__

def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if np.isnan(o) else float(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, float) and math.isnan(o):
        return None
    return o if isinstance(o, (str, int, float, bool, type(None))) else str(o)

print("<<RESULT>>" + json.dumps({"result": _clean(result), "citations": _clean(citations)}))
'''


def same_values(a, b) -> bool:
    """Deep comparison of computed vs reported (numbers within 0.1 %, strings normalised)."""
    from .citations import values_match
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(same_values(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same_values(x, y) for x, y in zip(a, b))
    if a is None or b is None or isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return False
    return values_match(a, b)


def _decimals(x) -> int | None:
    if isinstance(x, bool) or not isinstance(x, (int, float, str)):
        return None
    t = str(x).strip().replace("%", "").replace(",", "")
    try:
        float(t)
    except ValueError:
        return None
    return len(t.split(".")[1]) if "." in t else 0


def within_rounding(computed, reported) -> bool:
    """True if `computed` rounds to `reported` at the precision the authors used (e.g. 74.7 -> 75, 0.994 -> 0.99)."""
    if isinstance(computed, dict) and isinstance(reported, dict):
        keys = set(computed) & set(reported)
        return bool(keys) and all(within_rounding(computed[k], reported[k]) for k in keys)
    if isinstance(computed, (list, tuple)) and isinstance(reported, (list, tuple)):
        return len(computed) == len(reported) and all(within_rounding(a, b) for a, b in zip(computed, reported))
    d = _decimals(reported)
    try:
        c = float(str(computed).replace("%", "").replace(",", ""))
        r = float(str(reported).replace("%", "").replace(",", ""))
    except (TypeError, ValueError):
        return False
    if d is None:
        return False
    return abs(c - r) <= 0.5 * 10 ** (-d) + 1e-9


def _is_empty(x) -> bool:
    if x in (None, "", [], {}):
        return True
    if isinstance(x, dict):
        return all(_is_empty(v) or v == 0 for v in x.values())
    return False


def run_check(code: str, data_dir: Path, cited_dir: Path | None = None) -> dict:
    program = HARNESS.replace("__CODE__", textwrap.dedent(code))
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "check.py"
        script.write_text(program)
        try:
            proc = subprocess.run([sys.executable, "-I", str(script), str(data_dir.resolve()),
                                   str(cited_dir.resolve()) if cited_dir else ""],
                                  cwd=tmp, capture_output=True, text=True, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return {"status": "error", "error": f"timed out after {TIMEOUT_S}s"}
    out = proc.stdout
    if "<<RESULT>>" in out:
        payload = json.loads(out.split("<<RESULT>>", 1)[1].strip().splitlines()[0])
        res = payload.get("result")
        if not isinstance(res, dict):
            return {"status": "error", "error": "check did not set `result` to a dict"}
        status = "match" if res.get("match") is True else "mismatch" if res.get("match") is False else "inconclusive"
        note = None
        if status != "match" and "computed" in res and "reported" in res:
            if same_values(res["computed"], res["reported"]):
                status, note = "match", ("Flag corrected by the system: the computed value equals the reported value, "
                                         "so the check's own 'mismatch' flag was inconsistent.")
            elif within_rounding(res["computed"], res["reported"]):
                status, note = "match", ("Flag corrected by the system: the computed value rounds to the reported value "
                                         "at the precision the authors used.")
            elif status == "mismatch" and _is_empty(res["computed"]) and not _is_empty(res["reported"]):
                status, note = "inconclusive", ("The check returned no data (empty or zero) while the paper reports a value; "
                                                "this more likely reflects a selection error in the check than an error "
                                                "in the paper, so it is not counted as a discrepancy.")
        out = {"status": status, "result": res, "citations": payload.get("citations") or []}
        if note:
            out["note"] = note
        return out
    err = (proc.stderr or "").strip().splitlines()
    return {"status": "error", "error": "\n".join(err[-6:])[:1500]}


def run_checks(checks: list[dict], data_dir: Path, workers: int = 4, cited_dir: Path | None = None) -> list[dict]:
    def one(check):
        code = check.get("code") or ""
        outcome = run_check(code, data_dir, cited_dir) if code.strip() else {"status": "error", "error": "no code"}
        return {**check, **outcome}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, checks))
