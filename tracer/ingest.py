"""Ingestion: read every file in a paper folder and keep exact locations.

Every piece of evidence the system can cite has a stable locator:
  PDF pages     -> "<file> p.<n>"
  table rows    -> "<file> [sheet] row <n>"   (row = 1-based spreadsheet row)
  code / text   -> "<file> line <n>"
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

PDF_EXT = {".pdf"}
TABLE_EXT = {".csv", ".tsv", ".tab", ".xlsx", ".xls", ".xlsm"}
DOCX_EXT = {".docx"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".gif", ".svg", ".eps", ".bmp"}
RDATA_EXT = {".rda", ".rdata", ".rds"}
CODE_EXT = {".py", ".r", ".ipynb", ".m", ".jl", ".sh", ".do", ".sas", ".sql", ".rmd", ".qmd", ".js", ".c", ".cpp",
            ".java", ".stan", ".pl", ".sps", ".ado"}
TEXT_EXT = {".md", ".txt", ".rd", ".json", ".yaml", ".yml", ".tex", ".html", ".htm", ".xml", ".log", ".cfg",
            ".ini", ".toml", ""}  # "" = DESCRIPTION, LICENSE...

MAX_PREVIEW_ROWS = 8
MAX_TEXT_CHARS = 12000


@dataclass
class Page:
    file: str
    page: int
    text: str


@dataclass
class Table:
    file: str
    sheet: str | None
    n_rows: int
    n_cols: int
    preview: str          # first rows, raw (header=None), as CSV text
    note: str = ""


@dataclass
class TextFile:
    file: str
    kind: str             # "code" | "text"
    lines: list[str]


@dataclass
class Paper:
    paper_id: str
    root: Path
    files: dict = field(default_factory=dict)        # rel path -> sha256
    pages: list[Page] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    texts: list[TextFile] = field(default_factory=list)
    unreadable: list[dict] = field(default_factory=list)
    extra_root: Path | None = None                   # where resources cited by the paper were downloaded

    # ---- helpers used by other modules ----
    def path(self, rel: str) -> Path:
        """Real location of a file: 'cited/...' files live in extra_root, everything else in the paper folder."""
        if rel.startswith("cited/") and self.extra_root is not None:
            return self.extra_root / rel[len("cited/"):]
        return self.root / rel
    def pdf_files(self):
        return sorted({p.file for p in self.pages})

    def page_text(self, file: str, page: int) -> str | None:
        for p in self.pages:
            if p.file == file and p.page == page:
                return p.text
        return None

    def main_pdf(self) -> str | None:
        pdfs = self.pdf_files()
        for name in pdfs:
            if Path(name).name.lower() == "paper.pdf":
                return name
        return pdfs[0] if pdfs else None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_pdf(path: Path, rel: str) -> list[Page]:
    import pymupdf
    pages = []
    with pymupdf.open(path) as doc:
        for i, pg in enumerate(doc, start=1):
            pages.append(Page(rel, i, pg.get_text()))
    return pages


def _preview(df: pd.DataFrame) -> str:
    return df.head(MAX_PREVIEW_ROWS).to_csv(index=False, header=False)[:3000]


def _read_tables(path: Path, rel: str) -> list[Table]:
    ext = path.suffix.lower()
    out = []
    if ext in {".csv", ".tsv", ".tab"}:
        df = pd.read_csv(path, header=None, sep="," if ext == ".csv" else "\t", dtype=str,
                         keep_default_na=False, engine="python", on_bad_lines="skip")
        out.append(Table(rel, None, len(df), df.shape[1], _preview(df)))
    else:
        xl = pd.ExcelFile(path)
        for sheet in xl.sheet_names:
            df = xl.parse(sheet, header=None, dtype=str)
            out.append(Table(rel, sheet, len(df), df.shape[1], _preview(df.fillna(""))))
    return out


def _read_rdata(path: Path, rel: str) -> list[Table]:
    import pyreadr
    out = []
    for name, df in pyreadr.read_r(str(path)).items():
        out.append(Table(rel, name, len(df), df.shape[1],
                         df.head(MAX_PREVIEW_ROWS).to_csv(index=False)[:3000],
                         note="R object; columns shown in first preview line"))
    return out


def _read_text(path: Path, rel: str, kind: str) -> TextFile:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".ipynb":
        try:
            nb = json.loads(raw)
            raw = "\n".join("".join(c.get("source", [])) for c in nb.get("cells", []))
        except Exception:
            pass
    return TextFile(rel, kind, raw.splitlines())


def _read_docx(path: Path, rel: str) -> TextFile:
    """Word supplements: paragraphs and table rows become numbered lines (citable as `file, line n`)."""
    import docx
    d = docx.Document(str(path))
    lines = [p.text for p in d.paragraphs if p.text.strip()]
    for ti, table in enumerate(d.tables, start=1):
        lines.append(f"[Table {ti}]")
        for row in table.rows:
            lines.append(" | ".join(c.text.strip() for c in row.cells))
    return TextFile(rel, "text", lines)


def _add_file(paper: Paper, path: Path, rel: str) -> None:
    paper.files[rel] = sha256(path)
    ext = path.suffix.lower()
    try:
        if ext in PDF_EXT:
            paper.pages.extend(_read_pdf(path, rel))
        elif ext in TABLE_EXT:
            paper.tables.extend(_read_tables(path, rel))
        elif ext in RDATA_EXT:
            paper.tables.extend(_read_rdata(path, rel))
        elif ext in DOCX_EXT:
            paper.texts.append(_read_docx(path, rel))
        elif ext in IMAGE_EXT:
            paper.unreadable.append({"file": rel, "reason": "image file (figures are not analysed; captions in the PDF are)"})
        elif ext in CODE_EXT:
            paper.texts.append(_read_text(path, rel, "code"))
        elif ext in TEXT_EXT and path.stat().st_size < 2_000_000:
            paper.texts.append(_read_text(path, rel, "text"))
        else:
            paper.unreadable.append({"file": rel, "reason": f"unsupported type '{ext}'"})
    except Exception as exc:  # never crash on one bad file
        paper.unreadable.append({"file": rel, "reason": f"{type(exc).__name__}: {exc}"[:300]})


def load_paper(folder: Path) -> Paper:
    paper = Paper(folder.name, folder)
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        rel = path.relative_to(folder).as_posix()
        if any(part.startswith(".") for part in path.relative_to(folder).parts):
            continue
        _add_file(paper, path, rel)
    return paper


def add_cited_files(paper: Paper, rels: list[str]) -> None:
    """Make downloaded resources ('cited/...') part of the paper's evidence."""
    for rel in rels:
        path = paper.path(rel)
        if path.is_file() and rel not in paper.files:
            _add_file(paper, path, rel)


def _is_paper(d: Path) -> bool:
    """A paper folder has a PDF at its top level (paper.pdf in the competition format)."""
    return any(f.is_file() and f.suffix.lower() == ".pdf" for f in d.iterdir())


def load_collection(collection: Path) -> list[Paper]:
    """Accepts (a) a collection folder with one sub-folder per paper, (b) a single paper folder, or
    (c) a parent folder that contains a collection folder (e.g. the unzipped archive)."""
    collection = Path(collection)
    if _is_paper(collection):
        return [load_paper(collection)]                      # (b) a single paper folder
    folders = [d for d in sorted(collection.iterdir()) if d.is_dir() and not d.name.startswith(".")]
    paper_dirs = [d for d in folders if _is_paper(d)]
    if paper_dirs:
        return [load_paper(d) for d in paper_dirs]           # (a) a collection
    if len(folders) == 1:
        return load_collection(folders[0])                   # (c) one level down
    return []


# ---------------------------------------------------------------------------
# Rendering for the language model
# ---------------------------------------------------------------------------
def render_pdf(paper: Paper, file: str, max_chars: int = 140_000) -> str:
    parts = [f"[[FILE {file} | PAGE {p.page}]]\n{p.text}" for p in paper.pages if p.file == file]
    return "\n".join(parts)[:max_chars]


def render_supplements(paper: Paper, max_chars: int = 40_000) -> str:
    main = paper.main_pdf()
    parts = [f"[[FILE {p.file} | PAGE {p.page}]]\n{p.text}" for p in paper.pages if p.file != main]
    return "\n".join(parts)[:max_chars]


def render_tables(paper: Paper, max_chars: int = 30_000) -> str:
    parts = []
    for t in paper.tables:
        sheet = f" | SHEET {t.sheet}" if t.sheet else ""
        parts.append(f"[[TABLE {t.file}{sheet} | {t.n_rows} rows x {t.n_cols} cols]]"
                     f"{' (' + t.note + ')' if t.note else ''}\n{t.preview}")
    return "\n".join(parts)[:max_chars]


def render_texts(paper: Paper, max_chars: int = 30_000) -> str:
    parts = []
    for tf in paper.texts:
        numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(tf.lines, start=1))
        parts.append(f"[[{tf.kind.upper()} {tf.file}]]\n{numbered[:MAX_TEXT_CHARS]}")
    return "\n".join(parts)[:max_chars]


def inventory(paper: Paper) -> dict:
    return {
        "paper_id": paper.paper_id,
        "files": paper.files,
        "pdf_pages": {f: sum(1 for p in paper.pages if p.file == f) for f in paper.pdf_files()},
        "tables": [{"file": t.file, "sheet": t.sheet, "rows": t.n_rows, "cols": t.n_cols} for t in paper.tables],
        "texts": [{"file": t.file, "kind": t.kind, "lines": len(t.lines)} for t in paper.texts],
        "unreadable": paper.unreadable,
    }
