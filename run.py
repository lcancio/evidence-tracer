#!/usr/bin/env python3
"""Evidence Tracer — review every paper in a collection and trace each finding to its source.

Usage:
    python run.py path/to/one_paper_folder --out output        # a single paper
    python run.py --collection path/to/papers --out output      # a collection (one sub-folder per paper)
    python run.py --collection path/to/papers --provider gemini --model gemini-3.7-flash
    python run.py --collection path/to/papers --offline      # no model: honest fallback dossiers
"""
from __future__ import annotations

import argparse
import os
import platform
import sys
import threading
import warnings
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from tracer.dossier import write_outputs
from tracer.ingest import load_collection
from tracer.llm import LLM
from tracer.review import _table_fingerprints, review_collection, safe_review

_print_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def load_dotenv(path: Path = Path(".env")) -> None:
    """Read KEY=VALUE lines from .env into the environment (existing variables win)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if "=" in line:
            key, value = (s.strip() for s in line.split("=", 1))
            if key and value and key not in os.environ:
                os.environ[key] = value.strip('"').strip("'")


def default_provider() -> str:
    """LLM_PROVIDER wins; otherwise use the provider whose key is set (Gemini first)."""
    if os.environ.get("LLM_PROVIDER") in ("anthropic", "gemini"):
        return os.environ["LLM_PROVIDER"]
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return "gemini"


def main() -> int:
    warnings.filterwarnings("ignore")      # library notices (old Python, Excel styles) are not useful to the user
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", type=Path, help="a paper folder, or a collection folder (one sub-folder per paper)")
    ap.add_argument("--collection", "--paper", dest="collection", type=Path,
                    help="same as the positional argument: a single paper folder or a collection folder")
    ap.add_argument("--out", default=Path("output"), type=Path, help="where to write the dossiers")
    ap.add_argument("--provider", default=default_provider(), choices=["anthropic", "gemini"],
                    help="default: LLM_PROVIDER if set, otherwise whichever API key is present (Gemini first)")
    ap.add_argument("--model", default=os.environ.get("LLM_MODEL"), help="model id (default depends on provider)")
    ap.add_argument("--workers", type=int, default=5, help="papers reviewed in parallel")
    ap.add_argument("--no-cache", action="store_true", help="ignore cached model answers")
    ap.add_argument("--offline", action="store_true", help="run without a model (fallback dossiers only)")
    ap.add_argument("--no-fetch", action="store_true",
                    help="do not download open resources that the paper cites (rule 5a-ii); they are still listed")
    args = ap.parse_args()

    args.collection = args.collection or args.folder
    if args.collection is None:
        ap.error("give a paper folder or a collection folder")
    t0 = time.time()
    if not args.collection.is_dir():
        print(f"Collection folder not found: {args.collection}", file=sys.stderr)
        return 2
    log(f"Reading collection {args.collection} ...")
    papers = load_collection(args.collection)
    if not papers:
        print("No paper folders (folders containing a PDF) were found.", file=sys.stderr)
        return 2
    log(f"{len(papers)} papers: " + ", ".join(p.paper_id for p in papers))

    llm = None
    if not args.offline:
        cache = None if args.no_cache else Path(".cache") / "llm"
        llm = LLM(args.provider, args.model, cache_dir=cache)
        log(f"Model: {llm.provider} / {llm.model}")

    # table fingerprints (for shared-data detection) are computed in the background while papers are reviewed
    with ThreadPoolExecutor(max_workers=2) as bg, ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        fp_jobs = {p.paper_id: bg.submit(_table_fingerprints, p) for p in papers}
        cited_root = None if args.no_fetch else (args.out / "_cited")
        reviews = list(pool.map(lambda p: safe_review(p, llm, log, cited_root), papers))
        fps = {}
        for pid, job in fp_jobs.items():
            try:
                fps[pid] = job.result()
            except Exception:
                fps[pid] = {}
    log("Writing collection summary ...")
    col = review_collection(papers, reviews, llm, fps)

    run_info = {
        "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "papers": len(papers),
        "provider": llm.provider if llm else "offline",
        "model": llm.model if llm else None,
        "usage": llm.usage if llm else None,
        "estimated_cost_usd": llm.cost() if llm else 0.0,
        "wall_time_seconds": round(time.time() - t0, 1),
        "wall_time_seconds_per_paper": round((time.time() - t0) / len(papers), 1),
        "estimated_cost_usd_per_paper": round(llm.cost() / len(papers), 4) if llm and llm.cost() is not None else None,
        "python": platform.python_version(),
        "dossier_status": {r["paper_id"]: r["status"] for r in reviews},
    }
    write_outputs(args.out, reviews, col, run_info)
    log(f"Done in {run_info['wall_time_seconds']} s. Dossiers in {args.out}/  "
        f"(usage: {run_info['usage']}, cost: {run_info['estimated_cost_usd']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
