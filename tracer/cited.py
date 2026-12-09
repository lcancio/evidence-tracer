"""Resources cited by the paper (rule 5a-ii): find them, classify their access, and fetch the open ones.

Only identifiers and links that the paper (or its folder) itself cites are considered: data accessions,
data repositories, code repositories and direct links to data files. Nothing is searched for, and journal
pages, commentaries or other people's assessments are never fetched (rule 5b).

Every resource keeps a verified citation (the page or line where the paper cites it). Downloads are small
and time-boxed; anything controlled-access, large or unreachable is reported, never guessed.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from .citations import verify

USER_AGENT = "EvidenceTracer/1.0 (research reproducibility; contact via GitHub)"
TIMEOUT_S = 20
MAX_FILE_MB = 25
MAX_TOTAL_MB = 60
MAX_FILES = 25
GITHUB_MAX_FILE_MB = 10
FETCH_BUDGET_S = 75
DATA_EXT = {".csv", ".tsv", ".tab", ".txt", ".xlsx", ".xls", ".json", ".rda", ".rds", ".rdata", ".docx"}
CODE_EXT = {".py", ".r", ".rmd", ".qmd", ".ipynb", ".m", ".jl", ".sh", ".do", ".sas", ".sql", ".stan"}
DOC_EXT = {".md"}

# (type, regex, access, how to describe it)
PATTERNS = [
    ("dbGaP", r"\bphs\d{6}(?:\.v\d+\.p\d+)?", "controlled", "NCBI dbGaP study (controlled access)"),
    ("EGA", r"\bEGA[SD]\d{11}\b", "controlled", "European Genome-phenome Archive (controlled access)"),
    ("Synapse", r"\bsyn\d{6,9}\b", "controlled", "Synapse entity (usually requires an account and a data-use agreement)"),
    ("GEO", r"\bG(?:SE|DS)\d{3,7}\b", "public-large", "NCBI GEO series (public; raw data too large to fetch automatically)"),
    ("SRA/ENA", r"\b(?:PRJ(?:NA|EB|DB)\d{3,}|[SED]R[PRAX]\d{6,})\b", "public-large", "Sequence archive (public raw reads; too large to fetch automatically)"),
    ("ArrayExpress", r"\bE-[A-Z]{4}-\d+\b", "public-large", "ArrayExpress / BioStudies experiment (public; not fetched automatically)"),
    ("PRIDE", r"\bPXD\d{6}\b", "public-large", "PRIDE proteomics dataset (public; not fetched automatically)"),
    ("ClinicalTrials.gov", r"\bNCT\d{8}\b", "record", "Trial registration record"),
    ("Zenodo", r"(?:zenodo\.org/(?:record|records|doi)/|10\.5281/zenodo\.)(\d+)", "open", "Zenodo record"),
    ("Figshare", r"(?:figshare\.com/\S*?/|10\.6084/m9\.figshare\.)(\d{5,})", "open", "Figshare item"),
    ("Dryad", r"10\.5061/dryad\.[\w]+", "open-manual", "Dryad dataset (open; not fetched automatically)"),
    ("OSF", r"osf\.io/([a-z0-9]{5})\b", "open-manual", "OSF project (open; not fetched automatically)"),
    ("GitHub", r"github\.com/([\w.-]+/[\w.-]+)", "open", "GitHub repository"),
    ("GitLab", r"gitlab\.com/([\w.-]+/[\w.-]+)", "open-manual", "GitLab repository (not fetched automatically)"),
    ("Data file link", r"https?://[^\s\"'<>]+?\.(?:csv|tsv|txt|xlsx|xls|zip|rds|rda|json)(?:\b|$)", "open", "Direct link to a data file"),
]
# A repository cited as a package/library the authors used is software, not their data or analysis code
TOOL_WORDS = re.compile(r"\b(package|library|implementation|software|toolkit|tool|algorithm|plugin|framework)\b")
OWN_CODE_WORDS = re.compile(r"\b(our code|code (is|are) available|scripts|analysis code|source code|code and data|"
                            r"data and code|available (in|at|from) (their|our|the) repository|reproduce|replicat)")
NOT_DATA_HOSTS = ("sciencemag.org", "science.org/doi/full", "nature.com/articles", "nejm.org", "pnas.org/content",
                  "pmc.ncbi.nlm.nih.gov/articles/PMC", "doi.org/10.1038/s41586", "doi.org/10.1056", "doi.org/10.1126")


def _clean(s: str) -> str:
    return s.rstrip(".,;:)]}>'\"-")


def find_resources(paper) -> list[dict]:
    """Every data/code resource the paper or its folder cites, with a verified citation of where."""
    seen: dict[tuple, dict] = {}
    # PDF line breaks split long links ("Multicore-\nTSNE"): join them before matching
    sources = [(p.file, p.page, None, " ".join(re.sub(r"-\n\s*", "-", p.text).split())) for p in paper.pages]
    sources += [(t.file, None, i, line) for t in paper.texts for i, line in enumerate(t.lines, start=1)
                if not t.file.startswith("cited/")]
    for file, page, line, text in sources:
        for rtype, rx, access, desc in PATTERNS:
            for m in re.finditer(rx, text, re.I):
                full = _clean(m.group(0))
                ident = _clean(m.group(1)) if m.groups() else full
                if rtype == "Data file link" and any(h in full for h in NOT_DATA_HOSTS):
                    continue
                if rtype == "GitHub" and ident.lower().endswith((".git",)):
                    ident = ident[:-4]
                key = (rtype, ident.lower())
                if key in seen:
                    continue
                quote = text[max(0, m.start() - 60): m.end() + 40]
                c = {"file": file, "quote": quote}
                if page:
                    c["page"] = page
                if line:
                    c["line"] = line
                v = verify(paper, c)
                if v["status"] == "rejected":           # the shown context must be findable; fall back to the id itself
                    c["quote"] = full
                    v = verify(paper, c)
                ctx = text[max(0, m.start() - 120): m.end() + 60].lower()
                if rtype in ("GitHub", "GitLab") and TOOL_WORDS.search(ctx) and not OWN_CODE_WORDS.search(ctx):
                    access, desc = "tool", f"{rtype} repository of a software tool the authors used (not their analysis code)"
                else:
                    access, desc = dict((t, (a_, d_)) for t, _, a_, d_ in PATTERNS)[rtype]
                seen[key] = {"type": rtype, "id": ident, "matched": full, "access": access, "description": desc,
                             "status": "listed", "files": [], "note": "",
                             "citations": [v] if v["status"] != "rejected" else []}
    return list(seen.values())


# ---------------------------------------------------------------------------
def _get(url: str, max_mb: float = MAX_FILE_MB) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        size = r.headers.get("Content-Length")
        if size and int(size) > max_mb * 1e6:
            raise ValueError(f"file is {int(size) / 1e6:.0f} MB (limit {max_mb} MB)")
        data = r.read(int(max_mb * 1e6) + 1)
        if len(data) > max_mb * 1e6:
            raise ValueError(f"file larger than {max_mb} MB")
        return data


def _wanted(name: str) -> bool:
    ext = Path(name).suffix.lower()
    return ext in DATA_EXT | CODE_EXT | DOC_EXT


def _save(dest: Path, rel: str, data: bytes, state: dict) -> str | None:
    if state["files"] >= MAX_FILES or state["bytes"] + len(data) > MAX_TOTAL_MB * 1e6:
        return None
    safe = "/".join(re.sub(r"[^\w.-]", "_", part) for part in Path(rel).parts if part not in ("..", "/"))
    path = dest / safe
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    state["files"] += 1
    state["bytes"] += len(data)
    return safe


def _fetch_one(res: dict, dest: Path, state: dict) -> None:
    rtype, ident = res["type"], res["id"]
    key = re.sub(r"[^\w.-]", "_", f"{rtype}_{ident}")[:80]
    saved = []
    if rtype == "GitHub":
        repo = "/".join(ident.split("#")[0].split("?")[0].split("/")[:2])
        for name, data in _github_files(repo):
            s = _save(dest, f"{key}/{name}", data, state)
            if s:
                saved.append(s)
    elif rtype == "Zenodo":
        meta = json.loads(_get(f"https://zenodo.org/api/records/{ident}", max_mb=5))
        for f in meta.get("files", []):
            name = f.get("key") or f.get("filename", "")
            url = (f.get("links") or {}).get("self") or (f.get("links") or {}).get("download")
            if url and _wanted(name) and (f.get("size") or 0) <= MAX_FILE_MB * 1e6:
                s = _save(dest, f"{key}/{name}", _get(url), state)
                if s:
                    saved.append(s)
    elif rtype == "Figshare":
        meta = json.loads(_get(f"https://api.figshare.com/v2/articles/{ident}", max_mb=5))
        for f in meta.get("files", []):
            name, url = f.get("name", ""), f.get("download_url")
            if url and _wanted(name) and (f.get("size") or 0) <= MAX_FILE_MB * 1e6:
                s = _save(dest, f"{key}/{name}", _get(url), state)
                if s:
                    saved.append(s)
    elif rtype == "Data file link":
        name = Path(res["matched"].split("?")[0]).name
        data = _get(res["matched"])
        if name.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist():
                    if not info.is_dir() and _wanted(info.filename) and info.file_size <= MAX_FILE_MB * 1e6:
                        s = _save(dest, f"{key}/{info.filename}", z.read(info), state)
                        if s:
                            saved.append(s)
        else:
            s = _save(dest, f"{key}/{name}", data, state)
            if s:
                saved.append(s)
    res["files"] = [f"cited/{s}" for s in saved]
    res["status"] = "downloaded" if saved else "no data or code files found"


def _pick(items: list[tuple[str, int]]) -> list[str]:
    """Code first (small), then data tables from smallest to largest, within the size and count limits."""
    ok = [(n, sz) for n, sz in items if _wanted(n) and sz <= GITHUB_MAX_FILE_MB * 1e6]
    code = sorted((x for x in ok if Path(x[0]).suffix.lower() in CODE_EXT | DOC_EXT), key=lambda x: x[1])
    # data: top-level files first (inputs), deeper folders such as Results/ later; smaller first within a level
    data = sorted((x for x in ok if Path(x[0]).suffix.lower() in DATA_EXT),
                  key=lambda x: (x[0].count("/"), "result" in x[0].lower(), x[1]))
    chosen, total = [], 0
    for n, sz in code + data:
        if len(chosen) >= MAX_FILES or total + sz > MAX_TOTAL_MB * 1e6:
            continue
        chosen.append(n)
        total += sz
    return chosen


def _github_files(repo: str):
    """Yield (path, bytes) for the useful files of a public GitHub repo, without downloading the whole repo.
    Route 1: GitHub API file list + raw downloads. Route 2 (if the API is unreachable): a partial git clone."""
    try:
        tree = json.loads(_get(f"https://api.github.com/repos/{repo}/git/trees/HEAD?recursive=1", max_mb=20))["tree"]
        items = [(t["path"], int(t.get("size") or 0)) for t in tree if t.get("type") == "blob"]
        for name in _pick(items):
            yield name, _get(f"https://raw.githubusercontent.com/{repo}/HEAD/{urllib.parse.quote(name)}",
                             max_mb=GITHUB_MAX_FILE_MB)
        return
    except Exception as api_error:
        if not shutil.which("git"):
            raise api_error
    tmp = tempfile.mkdtemp(prefix="et_git_")
    try:
        url = f"https://github.com/{repo}"
        subprocess.run(["git", "clone", "--depth", "1", "--no-checkout", f"--filter=blob:limit={GITHUB_MAX_FILE_MB}m",
                        url, tmp], check=True, capture_output=True, timeout=60)
        listing = subprocess.run(["git", "-C", tmp, "ls-tree", "-r", "-l", "HEAD"], check=True,
                                 capture_output=True, text=True, timeout=30).stdout
        items = []
        for line in listing.splitlines():
            meta, _, name = line.partition("\t")
            parts = meta.split()
            if len(parts) >= 4 and parts[1] == "blob" and parts[3].isdigit():
                items.append((name, int(parts[3])))
        chosen = _pick(items)
        if chosen:
            subprocess.run(["git", "-C", tmp, "checkout", "HEAD", "--", *chosen], check=True,
                           capture_output=True, timeout=90)
        for name in chosen:
            yield name, (Path(tmp) / name).read_bytes()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch_resources(resources: list[dict], dest: Path) -> list[dict]:
    """Download the open resources into `dest` (small files only, time-boxed). Never raises."""
    state = {"files": 0, "bytes": 0}
    t0 = time.time()
    for res in resources:
        if res["access"] == "controlled":
            res["status"], res["note"] = "not downloadable", "controlled access: requires an approved data-use request"
            continue
        if res["access"] in ("public-large", "open-manual", "record", "tool"):
            res["status"] = "listed"
            res["note"] = {"public-large": "public, but raw data are too large to fetch within a review",
                           "open-manual": "open, but this repository type is not fetched automatically",
                           "record": "registry record, not a dataset",
                           "tool": "third-party software cited as a method; not needed to check the paper's results"}[res["access"]]
            continue
        if time.time() - t0 > FETCH_BUDGET_S:
            res["status"], res["note"] = "skipped", "time budget for downloads used up"
            continue
        try:
            _fetch_one(res, dest, state)
        except Exception as exc:  # network blocked, 404, too large, bad zip ...
            res["status"], res["note"] = "download failed", f"{type(exc).__name__}: {exc}"[:200]
    return resources
