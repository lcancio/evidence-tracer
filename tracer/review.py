"""Per-paper review pipeline and collection summary.

claims -> reproduction checks (+1 repair round) -> evidence assessment -> citation verification
-> safety rules. If any model step fails, a fallback dossier is still produced: a missing dossier
scores zero, an honest "cannot be assessed" does not.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import time
import traceback
from collections import defaultdict

from . import prompts
from .citations import verify_all
from .cited import FETCH_BUDGET_S, fetch_resources, find_resources
from .ingest import Paper, add_cited_files, render_pdf, render_supplements, render_tables, render_texts
from .llm import LLM
from .reproduce import run_checks

VERDICTS = ["Verified", "Contradicted", "Cannot be assessed"]   # labels required by the competition rubric
DECISIONS = ["Accept", "Minor revision", "Major revision", "Reject"]


def _fmt(**kw):
    return {**kw, "citation_spec": prompts.CITATION_SPEC}


def _context(paper: Paper) -> dict:
    return {"paper_id": paper.paper_id,
            "paper_text": render_pdf(paper, paper.main_pdf()) if paper.main_pdf() else "(no PDF)",
            "supplements": render_supplements(paper) or "(none)",
            "tables": render_tables(paper) or "(no data files)",
            "texts": render_texts(paper) or "(none)",
            "resources": "(none found)"}


def resources_text(resources: list[dict]) -> str:
    if not resources:
        return "(the paper and its folder cite no data or code repositories)"
    out = []
    for r in resources:
        where = ", ".join(c.get("locator", "") for c in r.get("citations", [])[:1])
        files = (" Files: " + ", ".join(r["files"][:15])) if r.get("files") else ""
        out.append(f"- [{r['type']}] {r['id']}: {r['description']}. Status: {r['status']}"
                   + (f" ({r['note']})" if r.get("note") else "") + f". Cited at {where or 'n/a'}.{files}")
    return "\n".join(out)


def _normalize_verdict(v: str, rationale: str = "") -> str:
    """Map any wording to the three rubric labels. Older wordings are accepted for robustness."""
    v = (v or "").strip().lower()
    for canon in VERDICTS:
        if v == canon.lower():
            return canon
    if "contradict" in v or ("not" in v and "support" in v) or "refut" in v:
        return "Contradicted"
    if "partial" in v:   # no partial label in the rubric: contradicted only if the rationale says something disagrees
        return "Contradicted" if re.search(r"contradict|disagree|mismatch|inconsisten|not match|differ",
                                           rationale or "", re.I) else "Cannot be assessed"
    if "verif" in v or "support" in v or "confirm" in v or "reproduc" in v:
        return "Verified"
    return "Cannot be assessed"


def _verified(paper, items, log, where, keep_uncited=False):
    """Verify the citations of a list of {text, citations} items. Items left without any
    verified citation are dropped (unless keep_uncited) so no unsupported statement survives."""
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        kept, rejected = verify_all(paper, it.get("citations"))
        log.extend({"where": where, **r} for r in rejected)
        if kept or keep_uncited:
            out.append({**it, "citations": kept})
        else:
            log.append({"where": where, "dropped_statement": it.get("text", "")[:300],
                        "reason": "no verifiable citation"})
    return out


# ---------------------------------------------------------------------------
def review_paper(paper: Paper, llm: LLM, log_fn=print, cited_root=None) -> dict:
    t0 = time.time()
    ctx = _context(paper)
    rejected_log: list[dict] = []
    review = {"paper_id": paper.paper_id, "status": "complete", "errors": []}

    # 0) resources the paper cites (rule 5a-ii): found now, downloaded in the background during step 1
    from concurrent.futures import ThreadPoolExecutor
    resources = find_resources(paper)
    fetch_pool, fetch_job = None, None
    if cited_root is not None and any(r["access"] == "open" for r in resources):
        paper.extra_root = Path(cited_root) / paper.paper_id
        fetch_pool = ThreadPoolExecutor(max_workers=1)
        fetch_job = fetch_pool.submit(fetch_resources, resources, paper.extra_root)
    else:
        fetch_resources([r for r in resources if r["access"] != "open"], Path("."))   # only sets statuses
        for r in resources:
            if r["access"] == "open" and r["status"] == "listed":
                r["note"] = "downloads disabled for this run"
    review["cited_resources"] = resources

    # 1) claims ---------------------------------------------------------------
    try:
        stage = llm.json(prompts.SYSTEM, prompts.CLAIMS.format(**_fmt(**ctx)), 8000, f"{paper.paper_id}:claims", effort="low")
    except Exception as exc:
        log_fn(f"[{paper.paper_id}] claim extraction failed: {exc}")
        return fallback_review(paper, f"claim extraction failed: {str(exc)[:300]}", time.time() - t0)

    claims = []
    for i, c in enumerate(stage.get("claims") or [], start=1):
        kept, rej = verify_all(paper, c.get("citations"))
        rejected_log.extend({"where": f"claim C{i}", **r} for r in rej)
        claims.append({**c, "id": c.get("id") or f"C{i}", "citations": kept})
    review.update(title=stage.get("title", paper.paper_id), summary=_trim_words(stage.get("summary", ""), 150),
                  claims=claims,
                  corrections=_verified(paper, stage.get("corrections"), rejected_log, "corrections"),
                  datasets_used=_verified(paper, stage.get("datasets_used"), rejected_log, "datasets", keep_uncited=True))
    claims_json = json.dumps([{k: c.get(k) for k in ("id", "claim", "reported_values", "citations")} for c in claims],
                             ensure_ascii=False, indent=1)
    log_fn(f"[{paper.paper_id}] {len(claims)} claims")
    if fetch_job is not None:
        try:
            fetch_job.result(timeout=FETCH_BUDGET_S + 60)
        except Exception as exc:
            review["errors"].append(f"downloading cited resources failed: {str(exc)[:200]}")
        fetch_pool.shutdown(wait=False)
        add_cited_files(paper, [f for r in resources for f in r.get("files", [])])
        n_files = sum(len(r.get("files", [])) for r in resources)
        log_fn(f"[{paper.paper_id}] cited resources: {len(resources)} found, {n_files} file(s) downloaded")
        ctx = _context(paper)
    ctx["resources"] = resources_text(resources)

    # 2) reproduction ---------------------------------------------------------
    checks, not_runnable = [], []
    try:
        plan = llm.json(prompts.SYSTEM, prompts.PLAN.format(**_fmt(**ctx, claims=claims_json)), 12000,
                        f"{paper.paper_id}:plan", effort="medium")
        checks = run_checks((plan.get("checks") or [])[:12], paper.root, cited_dir=paper.extra_root)
        not_runnable = plan.get("not_runnable") or []
        failed = [c for c in checks if c["status"] == "error"]
        if failed:
            fixed = llm.json(prompts.SYSTEM, prompts.REPAIR.format(
                tables=ctx["tables"],
                failed=json.dumps([{k: c.get(k) for k in ("id", "claim_id", "kind", "description", "code", "error")}
                                   for c in failed], ensure_ascii=False, indent=1)), 10000, f"{paper.paper_id}:repair", effort="low")
            rerun = {c["id"]: c for c in run_checks(fixed.get("checks") or [], paper.root, cited_dir=paper.extra_root)}
            checks = [rerun.get(c["id"], c) if c["status"] == "error" else c for c in checks]
    except Exception as exc:
        review["errors"].append(f"reproduction step failed: {str(exc)[:300]}")
        log_fn(f"[{paper.paper_id}] reproduction failed: {exc}")
    for c in checks:  # verify the citations each check produced
        kept, rej = verify_all(paper, c.get("citations"))
        rejected_log.extend({"where": f"check {c.get('id')}", **r} for r in rej)
        c["citations"] = kept
    review["checks"] = checks
    review["not_runnable"] = not_runnable
    log_fn(f"[{paper.paper_id}] checks: " + ", ".join(f"{c['id']}={c['status']}" for c in checks))

    # 3) assessment -----------------------------------------------------------
    checks_json = json.dumps([{k: c.get(k) for k in ("id", "claim_id", "kind", "description", "status", "result", "error")}
                              for c in checks], ensure_ascii=False, indent=1)
    try:
        assess = llm.json(prompts.SYSTEM, prompts.ASSESS.format(**_fmt(**ctx, claims=claims_json, checks=checks_json)),
                          12000, f"{paper.paper_id}:assess", effort="medium")
    except Exception as exc:
        review["errors"].append(f"assessment failed: {str(exc)[:300]}")
        assess = {}

    review["evidence"] = apply_safety_rules(paper, claims, assess.get("evidence") or [], checks, rejected_log)
    review["not_verified"] = _verified(paper, assess.get("not_verified"), rejected_log, "not_verified", keep_uncited=True)
    problems = _verified(paper, assess.get("documented_problems"), rejected_log, "problems")
    # Rule 5b: problems that rest only on a correction/erratum/commentary file are context, not our own finding
    own, context = [], []
    for pr in problems:
        files = [str(c.get("file", "")).lower() for c in pr.get("citations", [])]
        if files and all(re.search(r"correct|errat|retract|comment|review|reply|response", f) for f in files):
            context.append(pr)
        else:
            own.append(pr)
    review["documented_problems"] = own
    review["corrections"] = review.get("corrections", []) + [{"text": c.get("text"), "citations": c.get("citations")}
                                                             for c in context]
    review["missing_information"] = _verified(paper, assess.get("missing_information"), rejected_log, "missing",
                                              keep_uncited=True)
    review["questions"] = [q for q in assess.get("questions") or [] if isinstance(q, str)]
    rec = assess.get("recommendation") or {}
    decision = next((d for d in DECISIONS if d.lower() == str(rec.get("decision", "")).strip().lower()), None)
    rationale = rec.get("rationale", "Assessment step did not return a recommendation.")
    open_mismatches = [c["id"] for c in checks if c["status"] == "mismatch"]
    if decision == "Accept" and (open_mismatches or review["documented_problems"]):
        decision = "Minor revision"
        rationale += (" [Adjusted from Accept by the system: documented problems"
                      + (f" and non-reproduced checks ({', '.join(open_mismatches)})" if open_mismatches else "")
                      + " must be addressed before acceptance.]")
    review["recommendation"] = {"decision": decision or "Not determined",
                                "confidence": rec.get("confidence", "low") if decision else "none",
                                "rationale": rationale}
    if review["errors"]:
        review["status"] = "partial"
    review["rejected_citations"] = rejected_log
    review["seconds"] = round(time.time() - t0, 1)
    return review


def apply_safety_rules(paper, claims, evidence, checks, log):
    """Verdicts must rest on verified citations and agree with our own recomputation."""
    by_claim = {e.get("claim_id"): e for e in evidence if isinstance(e, dict)}
    checks_by_claim = defaultdict(list)
    for c in checks:
        checks_by_claim[c.get("claim_id")].append(c)
    out = []
    for c in claims:
        e = by_claim.get(c["id"], {})
        kept, rej = verify_all(paper, e.get("citations"))
        log.extend({"where": f"evidence {c['id']}", **r} for r in rej)
        cites = kept + [x for ch in checks_by_claim[c["id"]] for x in ch.get("citations", [])]
        verdict = _normalize_verdict(e.get("verdict"), e.get("rationale", "")) if e else "Cannot be assessed"
        rationale = e.get("rationale") or "The assessment step returned no evaluation for this claim."
        notes = []
        mism = [ch["id"] for ch in checks_by_claim[c["id"]] if ch["status"] == "mismatch"]
        match = [ch["id"] for ch in checks_by_claim[c["id"]] if ch["status"] == "match"]
        if mism and verdict == "Verified":
            verdict = "Cannot be assessed"
            notes.append(f"Changed from Verified: check(s) {', '.join(mism)} did not reproduce the reported value, "
                         "so the evidence is mixed.")
        if not cites and verdict != "Cannot be assessed":
            verdict = "Cannot be assessed"
            notes.append("No citation could be verified against the source files, so no verdict is given.")
        out.append({"claim_id": c["id"], "verdict": verdict, "basis": e.get("basis", ""),
                    "rationale": rationale, "notes": notes, "checks_matched": match, "checks_mismatched": mism,
                    "citations": _dedupe(cites)})
    return out


def _dedupe(cites):
    seen, out = set(), []
    for c in cites:
        k = (c.get("locator"), c.get("quote") or c.get("value"))
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out


def _trim_words(text, n):
    words = (text or "").split()
    return " ".join(words[:n]) + ("…" if len(words) > n else "")


# ---------------------------------------------------------------------------
def fallback_review(paper: Paper, reason: str, seconds: float = 0.0) -> dict:
    try:
        resources = find_resources(paper)
        fetch_resources([r for r in resources if r["access"] != "open"], Path("."))
        for r in resources:
            if r["access"] == "open":
                r["note"] = "downloads not attempted in this run"
    except Exception:
        resources = []
    out = _fallback_core(paper, reason, seconds)
    out["cited_resources"] = resources
    return out


def _fallback_core(paper: Paper, reason: str, seconds: float = 0.0) -> dict:
    """No model available: still return a valid, honest dossier using only verifiable text."""
    main = paper.main_pdf()
    claims = []
    if main:
        text = " ".join(p.text for p in paper.pages if p.file == main and p.page <= 2)
        sentences = re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text))
        markers = re.compile(r"\b(we found|we show|results|conclusion|significant|associated|increased|reduced|"
                             r"improved|detected|identified|demonstrate)\b", re.I)
        picked = [s for s in sentences if 60 <= len(s) <= 400 and markers.search(s)][:5]
        for i, s in enumerate(picked, start=1):
            kept, _ = verify_all(paper, [{"file": main, "page": 1, "quote": s[:250]}])
            claims.append({"id": f"C{i}", "claim": s, "kind": "unknown", "reported_values": [], "citations": kept})
    return {"paper_id": paper.paper_id, "status": "fallback", "errors": [reason],
            "title": paper.paper_id, "summary": "Automated review could not be completed; claims below were "
            "extracted heuristically from the first pages and have not been assessed.",
            "claims": claims, "corrections": [], "datasets_used": [], "checks": [], "not_runnable": [],
            "evidence": [{"claim_id": c["id"], "verdict": "Cannot be assessed", "basis": "not verifiable with supplied material",
                          "rationale": "The review model was unavailable.", "notes": [], "checks_matched": [],
                          "checks_mismatched": [], "citations": c["citations"]} for c in claims],
            "not_verified": [], "documented_problems": [], "missing_information": [], "questions": [],
            "recommendation": {"decision": "Not determined", "confidence": "none", "rationale": reason},
            "rejected_citations": [], "seconds": round(seconds, 1)}


def safe_review(paper: Paper, llm: LLM | None, log_fn=print, cited_root=None) -> dict:
    if llm is None:
        return fallback_review(paper, "no model configured (offline mode)")
    try:
        return review_paper(paper, llm, log_fn, cited_root)
    except Exception as exc:
        log_fn(f"[{paper.paper_id}] unexpected error: {exc}\n{traceback.format_exc()[-800:]}")
        return fallback_review(paper, f"unexpected error: {exc}")


# ---------------------------------------------------------------------------
def shared_files(papers: list[Paper]) -> list[dict]:
    owners = defaultdict(list)
    for p in papers:
        for f, h in p.files.items():
            if not f.lower().endswith(("readme.md", "license")):
                owners[h].append((p.paper_id, f))
    return [{"sha256": h, "files": [{"paper_id": pid, "file": f} for pid, f in v]}
            for h, v in owners.items() if len({pid for pid, _ in v}) > 1]


def _table_fingerprints(paper: Paper) -> dict:
    """Content fingerprints of each table (order-insensitive), to catch the same data saved under other names."""
    import hashlib
    from .citations import _load_table
    out = {}
    for t in paper.tables:
        try:
            df = _load_table(str(paper.path(t.file)), t.sheet)
        except Exception:
            continue
        rows = sorted("|".join(str(v).strip().lower() for v in r) for r in df.astype(str).values.tolist())
        rows = [r for r in rows if r.replace("|", "").replace("nan", "").strip()]
        if len(rows) >= 3:
            out[f"{t.file}" + (f" [{t.sheet}]" if t.sheet else "")] = hashlib.sha256("\n".join(rows).encode()).hexdigest()
    return out


def candidate_links(papers: list[Paper], reviews: list[dict], fps: dict | None = None) -> list[dict]:
    links = []
    fps = fps if fps is not None else {p.paper_id: _table_fingerprints(p) for p in papers}
    seen = defaultdict(list)
    for pid, d in fps.items():
        for name, h in d.items():
            seen[h].append(f"{pid}/{name}")
    links += [{"type": "identical table content", "items": v} for v in seen.values()
              if len({x.split("/")[0] for x in v}) > 1]
    stop = {"study", "studies", "cohort", "cohorts", "data", "dataset", "datasets", "the", "for", "with", "from",
            "and", "project", "database", "sample", "samples", "bank", "biobank", "center", "centre", "research",
            "disease", "diseases", "university", "national", "institute", "institutes", "consortium", "hospital",
            "clinic", "clinical", "health", "medical", "program", "programme", "registry", "trial", "trials",
            "patients", "controls", "healthy", "individuals", "subjects", "group", "groups", "public", "cancer",
            "genome", "atlas", "tissue", "brain", "blood", "family", "families", "familial", "unrelated", "age",
            "matched", "collection", "repository", "archive", "resource", "foundation", "network", "initiative",
            "alzheimer", "alzheimers", "duke", "american", "european", "international"}
    names = {r["paper_id"]: {w for d in r.get("datasets_used", []) for w in re.findall(r"[a-z0-9]{3,}", str(d.get("name", "")).lower())} - stop
             for r in reviews}
    ids = list(names)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            common = names[a] & names[b]
            if common:
                links.append({"type": "dataset name overlap", "items": [a, b], "shared_terms": sorted(common)})
    return links


def review_collection(papers: list[Paper], reviews: list[dict], llm: LLM | None, fps: dict | None = None) -> dict:
    shared = shared_files(papers)
    out = {"shared_files": shared, "overview": "", "conflicting_findings": [], "shared_data": [],
           "further_evidence": [], "errors": []}
    if llm is None:
        out["overview"] = "Collection summary requires the review model (offline mode)."
        return out
    if len(reviews) == 1:
        out["overview"] = ("Single-paper run: there are no other papers to compare. See the dossier for the "
                           "paper's own findings.")
        out["candidate_links"] = candidate_links(papers, reviews, fps)
        return out
    digest = []
    for r in reviews:
        digest.append({"paper_id": r["paper_id"], "title": r.get("title"), "summary": r.get("summary"),
                       "datasets_used": [d.get("name") for d in r.get("datasets_used", [])],
                       "documented_problems": [x.get("text") for x in r.get("documented_problems", [])][:5],
                       "claims": [{"id": c["id"], "claim": c.get("claim"),
                                   "verdict": next((e["verdict"] for e in r["evidence"] if e["claim_id"] == c["id"]), None),
                                   "citations": [{"file": x.get("file"), "page": x.get("page"), "quote": x.get("quote")}
                                                 for x in c.get("citations", []) if x.get("page")]}
                                  for c in r.get("claims", [])]})
    links = candidate_links(papers, reviews, fps)
    out["candidate_links"] = links
    digest_text = json.dumps({"papers": digest, "identical_files_across_papers": shared,
                              "candidate_links": links}, ensure_ascii=False, indent=1)
    try:
        res = llm.json(prompts.SYSTEM, prompts.COLLECTION.format(digest=digest_text), 6000, "collection", effort="low")
    except Exception as exc:
        out["errors"].append(str(exc))
        out["overview"] = "The collection summary step failed; see per-paper dossiers."
        return out
    by_id = {p.paper_id: p for p in papers}
    rejected = []

    def verify_items(items, keep_uncited):
        kept_items = []
        for it in items or []:
            cites = []
            for c in it.get("citations") or []:
                p = by_id.get(c.get("paper_id"))
                if p:
                    k, rej = verify_all(p, [c])
                    cites += k
                    rejected.extend(rej)
            if cites or keep_uncited:
                kept_items.append({**it, "citations": cites})
        return kept_items

    out.update(overview=res.get("overview", ""),
               conflicting_findings=verify_items(res.get("conflicting_findings"), keep_uncited=False),
               shared_data=verify_items(res.get("shared_data"), keep_uncited=True),
               further_evidence=res.get("further_evidence") or [],
               rejected_citations=rejected)
    return out
