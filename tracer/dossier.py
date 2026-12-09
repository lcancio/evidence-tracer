"""Write the review dossiers (Markdown + JSON) and the collection summary."""
from __future__ import annotations

import json
from pathlib import Path

ICON = {"Verified": "✅", "Contradicted": "❌", "Cannot be assessed": "⚪"}


def cite(c: dict) -> str:
    text = c.get("quote") or c.get("value")
    snippet = f' — "{_short(text, 160)}"' if text else ""
    flag = " (location corrected by verifier)" if c.get("status") == "corrected" else ""
    return f"`{c.get('locator')}`{snippet}{flag}"


def _short(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def cites_md(cites, indent="  ") -> str:
    return "".join(f"\n{indent}- {cite(c)}" for c in cites or []) or f"\n{indent}- _no verifiable location_"


def paper_markdown(r: dict) -> str:
    L = [f"# Review dossier — {r.get('title') or r['paper_id']}",
         f"**Paper ID:** `{r['paper_id']}` · **Review status:** {r['status']}"]
    if r.get("errors"):
        L.append("> ⚠️ " + " | ".join(r["errors"]))

    L += ["", "## 1. Summary", r.get("summary") or "_not available_"]

    L += ["", "## 2. Main claims"]
    for c in r.get("claims", []):
        L.append(f"**{c['id']}.** {c.get('claim')}{cites_md(c.get('citations'))}")

    L += ["", "## 3. Evidence check",
          "| Claim | Verdict | Basis |", "|---|---|---|"]
    for e in r.get("evidence", []):
        L.append(f"| {e['claim_id']} | {ICON.get(e['verdict'], '')} {e['verdict']} | {e.get('basis') or ''} |")
    for e in r.get("evidence", []):
        L.append(f"\n**{e['claim_id']} — {e['verdict']}.** {e.get('rationale', '')}")
        for n in e.get("notes", []):
            L.append(f"\n> Note: {n}")
        if e.get("checks_matched") or e.get("checks_mismatched"):
            L.append(f"\nChecks reproduced: {', '.join(e['checks_matched']) or 'none'} · "
                     f"not reproduced: {', '.join(e['checks_mismatched']) or 'none'}")
        L.append("\nEvidence:" + cites_md(e.get("citations")))

    L += ["", "## 4. Data and code check"]
    checks = r.get("checks", [])
    groups = [("Verified (our recomputation matches the paper)", "match"),
              ("Failed (our recomputation does not match)", "mismatch"),
              ("Inconclusive", "inconclusive"), ("Could not be run", "error")]
    if not checks:
        L.append("_No analysis checks were run._")
    for title, status in groups:
        items = [c for c in checks if c["status"] == status]
        if not items:
            continue
        L.append(f"\n**{title}**")
        for c in items:
            res = c.get("result") or {}
            detail = (f"computed **{res.get('computed')}** vs reported **{res.get('reported')}**"
                      f"{' (tolerance ' + str(res['tolerance']) + ')' if res.get('tolerance') else ''}. "
                      f"{res.get('detail', '')}") if res else f"error: `{_short(c.get('error', ''), 200)}`"
            L.append(f"- **{c['id']}** [{c.get('kind')}, claim {c.get('claim_id') or '—'}] "
                     f"{c.get('description', '')}: {detail}"
                     + (f" _({c['note']})_" if c.get("note") else "")
                     + cites_md(c.get('citations'), '    '))
    nr = r.get("not_runnable", []) + [{"claim_id": None, "reason": x.get("text")} for x in r.get("not_verified", [])]
    if nr:
        L.append("\n**Not verifiable with the supplied material**")
        for x in r.get("not_runnable", []):
            L.append(f"- {('[' + x['claim_id'] + '] ') if x.get('claim_id') else ''}{x.get('reason')}")
        for x in r.get("not_verified", []):
            L.append(f"- {x.get('text')}" + (cites_md(x.get("citations"), "    ") if x.get("citations") else ""))

    res = r.get("cited_resources") or []
    L.append("\n**Resources cited by the paper** (data and code outside the folder, rule 5a-ii)")
    if not res:
        L.append("- None found: the paper and its folder cite no data or code repositories.")
    for x in res:
        files = f" Downloaded: {', '.join(f'`{f}`' for f in x['files'][:8])}." if x.get("files") else ""
        L.append(f"- **{x['type']} {x['id']}**: {x['description']}. Status: {x['status']}"
                 + (f" ({x['note']})" if x.get("note") else "") + f".{files}" + cites_md(x.get("citations"), "    "))
    L += ["", "## 5. Reporting gaps", "### 5a. Documented problems"]
    probs = r.get("documented_problems", [])
    L += [f"- **[{p.get('severity', '')}]** {p.get('text')}{cites_md(p.get('citations'), '    ')}" for p in probs] \
        or ["_None documented._"]
    if r.get("corrections"):
        L.append("\n_Context, not a finding of this review: author corrections supplied in the folder were used only to "
                 "identify the final reported values._")
        L += [f"- {c.get('text')}{cites_md(c.get('citations'), '    ')}" for c in r["corrections"]]
    L.append("\n### 5b. Missing information")
    L += [f"- {m.get('text')}" + (cites_md(m.get("citations"), "    ") if m.get("citations") else "")
          for m in r.get("missing_information", [])] or ["_None identified._"]

    L += ["", "## 6. Questions for the authors"]
    L += [f"{i}. {q}" for i, q in enumerate(r.get("questions", []), start=1)] or ["_None._"]

    rec = r.get("recommendation", {})
    L += ["", "## 7. Recommendation",
          f"**{rec.get('decision')}** — confidence: **{rec.get('confidence')}**", "", rec.get("rationale", "")]

    n_rej = len(r.get("rejected_citations", []))
    L += ["", "---", f"_Traceability: every location above was checked against the source files. "
          f"{n_rej} model-proposed citation(s) failed verification and were removed "
          f"(see `{r['paper_id']}.json` → `rejected_citations`). Review time: {r.get('seconds', 0)} s._"]
    return "\n".join(L) + "\n"


def collection_markdown(col: dict, reviews: list[dict], run_info: dict) -> str:
    L = ["# Collection summary", "", col.get("overview") or "", "",
         "| Paper | Recommendation | ✅ Verified | ❌ Contradicted | ⚪ Cannot be assessed |", "|---|---|---|---|---|"]
    for r in reviews:
        counts = {v: sum(1 for e in r.get("evidence", []) if e["verdict"] == v) for v in ICON}
        rec = r.get("recommendation", {})
        L.append(f"| [{r['paper_id']}]({r['paper_id']}.md) | {rec.get('decision')} ({rec.get('confidence')}) | "
                 + " | ".join(str(counts[v]) for v in ICON) + " |")

    def section(title, items):
        L.extend(["", f"## {title}"])
        if not items:
            L.append("_None found._")
        for it in items:
            papers = ", ".join(it.get("papers", []))
            L.append(f"- {it.get('text')}" + (f" _(papers: {papers})_" if papers else "")
                     + (cites_md(it.get("citations"), "    ") if it.get("citations") else ""))

    section("Conflicting findings across papers", col.get("conflicting_findings"))
    section("Studies that share the same data", col.get("shared_data"))
    if col.get("shared_files"):
        L.append("\nIdentical files (same SHA-256) found in more than one paper folder:")
        for s in col["shared_files"]:
            L.append("- " + ", ".join(f"`{f['paper_id']}/{f['file']}`" for f in s["files"]))
    if col.get("candidate_links"):
        L.append("\nLinks detected automatically (identical table content or dataset-name overlap):")
        for l in col["candidate_links"]:
            L.append(f"- {l.get('type')}: " + ", ".join(f"`{x}`" for x in l.get("items", []))
                     + (f" (shared terms: {', '.join(l.get('shared_terms', []))})" if l.get("shared_terms") else ""))
    section("Further evidence needed", col.get("further_evidence"))

    L += ["", "## Run details", "```", json.dumps(run_info, indent=2), "```"]
    return "\n".join(L) + "\n"


def write_outputs(out_dir: Path, reviews: list[dict], col: dict, run_info: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for r in reviews:
        (out_dir / f"{r['paper_id']}.md").write_text(paper_markdown(r), encoding="utf-8")
        (out_dir / f"{r['paper_id']}.json").write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "collection_summary.md").write_text(collection_markdown(col, reviews, run_info), encoding="utf-8")
    (out_dir / "collection_summary.json").write_text(
        json.dumps({**col, "run": run_info}, ensure_ascii=False, indent=2), encoding="utf-8")
    from .report import report_html
    (out_dir / "report.html").write_text(report_html(reviews, col, run_info), encoding="utf-8")
