"""Self-contained HTML report (one file, no external assets) for reading all dossiers at once."""
from __future__ import annotations

import html
import json

VERDICT_CLASS = {"Verified": "ok", "Contradicted": "bad", "Cannot be assessed": "na"}
CHECK_CLASS = {"match": "ok", "mismatch": "bad", "inconclusive": "part", "error": "na"}
CHECK_LABEL = {"match": "Reproduced", "mismatch": "Not reproduced", "inconclusive": "Inconclusive", "error": "Could not run"}
REC_CLASS = {"Accept": "ok", "Minor revision": "part", "Major revision": "warn", "Reject": "bad"}


def e(x) -> str:
    return html.escape("" if x is None else str(x))


def _val(v) -> str:
    """Readable value: dicts as 'key: value' lines; long nested values shortened (full text on hover)."""
    def short(x, n=40):
        t = json.dumps(x, ensure_ascii=False) if isinstance(x, (dict, list)) else str(x)
        return f'<span title="{e(t)}">{e(t if len(t) <= n else t[:n - 1] + "…")}</span>'
    if isinstance(v, dict):
        return "".join(f'<div class="kv"><span class="k">{e(k)}</span> {short(x)}</div>' for k, x in v.items() if not isinstance(x, (dict, list)) or len(v) <= 4)
    if isinstance(v, list):
        return short(v, 120)
    return e(v)


def cites_html(cites) -> str:
    if not cites:
        return '<p class="muted">No verifiable location.</p>'
    items = []
    for c in cites:
        text = c.get("quote") or c.get("value")
        fixed = ' <span class="tag">location corrected by verifier</span>' if c.get("status") == "corrected" else ""
        items.append(f'<li><code>{e(c.get("locator"))}</code>{fixed}'
                     + (f'<blockquote>{e(text)}</blockquote>' if text else "") + "</li>")
    return '<ul class="cites">' + "".join(items) + "</ul>"


def paper_html(r: dict) -> str:
    rec = r.get("recommendation", {})
    claims = {c["id"]: c for c in r.get("claims", [])}
    rows = []
    for ev in r.get("evidence", []):
        c = claims.get(ev["claim_id"], {})
        notes = "".join(f'<p class="note">{e(n)}</p>' for n in ev.get("notes", []))
        rows.append(f"""
<details class="claim">
  <summary><span class="cid">{e(ev['claim_id'])}</span>
    <span class="chip {VERDICT_CLASS.get(ev['verdict'], 'na')}">{e(ev['verdict'])}</span>
    <span class="ctext">{e(c.get('claim'))}</span></summary>
  <div class="body">
    <p><b>Basis:</b> {e(ev.get('basis') or '—')}</p>
    <p>{e(ev.get('rationale'))}</p>{notes}
    <h5>Where the paper makes the claim</h5>{cites_html(c.get('citations'))}
    <h5>Evidence</h5>{cites_html(ev.get('citations'))}
  </div>
</details>""")

    checks = []
    for ch in r.get("checks", []):
        res = ch.get("result") or {}
        st = ch.get("status", "error")
        body = (f"<td>{_val(res.get('computed'))}</td><td>{_val(res.get('reported'))}</td>" if res
                else f'<td colspan="2" class="muted">{e((ch.get("error") or "")[-200:])}</td>')
        note = f'<p class="note">{e(ch["note"])}</p>' if ch.get("note") else ""
        checks.append(f"""<tr><td><b>{e(ch.get('id'))}</b><br><span class="muted">{e(ch.get('kind'))} · {e(ch.get('claim_id') or '—')}</span></td>
<td>{e(ch.get('description'))}{note}
<details class="mini"><summary>sources &amp; code</summary>{cites_html(ch.get('citations'))}<pre>{e(ch.get('code'))}</pre></details></td>
{body}<td><span class="chip {CHECK_CLASS.get(st, 'na')}">{CHECK_LABEL.get(st, st)}</span></td></tr>""")
    checks_html = ("<table class='checks'><thead><tr><th>Check</th><th>What we recomputed</th><th>Computed</th>"
                   "<th>Reported</th><th>Result</th></tr></thead><tbody>" + "".join(checks) + "</tbody></table>"
                   ) if checks else '<p class="muted">No analysis checks were run.</p>'
    nr = "".join(f"<li>{('[' + e(x.get('claim_id')) + '] ') if x.get('claim_id') else ''}{e(x.get('reason'))}</li>"
                 for x in r.get("not_runnable", []))
    nr += "".join(f"<li>{e(x.get('text'))}</li>" for x in r.get("not_verified", []))

    def items(lst, sev=False):
        if not lst:
            return '<p class="muted">None.</p>'
        return "".join(f"""<div class="item">{('<span class="sev">' + e(x.get('severity')) + '</span> ') if sev and x.get('severity') else ''}{e(x.get('text'))}
<details class="mini"><summary>sources</summary>{cites_html(x.get('citations'))}</details></div>""" for x in lst)

    corrections = [{"text": c.get("text") or "", "citations": c.get("citations")} for c in r.get("corrections", [])]
    errs = f'<p class="warnbox">{e(" | ".join(r["errors"]))}</p>' if r.get("errors") else ""
    res = r.get("cited_resources") or []
    status_cls = {"downloaded": "ok", "not downloadable": "bad", "download failed": "warn", "listed": "na",
                  "skipped": "na", "no data or code files found": "na"}
    resources_html = ("<table><thead><tr><th>Resource</th><th>What it is</th><th>Status</th><th>Cited at</th></tr></thead><tbody>"
        + "".join(f"<tr><td><b>{e(x['type'])}</b><br><code>{e(x['id'])}</code></td><td>{e(x['description'])}"
                  + (f"<br><span class='muted'>{e(', '.join(x['files'][:6]))}</span>" if x.get('files') else "")
                  + f"</td><td><span class='chip {status_cls.get(x['status'], 'na')}'>{e(x['status'])}</span>"
                  + (f"<br><span class='muted'>{e(x.get('note'))}</span>" if x.get('note') else "")
                  + f"</td><td>{cites_html(x.get('citations'))}</td></tr>" for x in res)
        + "</tbody></table>") if res else '<p class="muted">None found: the paper and its folder cite no data or code repositories.</p>'

    qs = "".join(f"<li>{e(q)}</li>" for q in r.get("questions", [])) or "<li class='muted'>None.</li>"
    return f"""
<section class="paper" id="p-{e(r['paper_id'])}">
  <div class="phead">
    <div><p class="pid">{e(r['paper_id'])}</p><h2>{e(r.get('title'))}</h2></div>
    <div class="rec {REC_CLASS.get(rec.get('decision'), 'na')}"><span>{e(rec.get('decision'))}</span>
      <small>confidence: {e(rec.get('confidence'))}</small></div>
  </div>
  {errs}
  <h3>1 · Summary</h3><p>{e(r.get('summary'))}</p>
  <h3>2–3 · Main claims and evidence check</h3>{''.join(rows) or '<p class="muted">No claims.</p>'}
  <h3>4 · Data and code check</h3>{checks_html}
  {('<h4>Not verifiable with the supplied material</h4><ul>' + nr + '</ul>') if nr else ''}
  <h4>Resources cited by the paper (data and code outside the folder)</h4>{resources_html}
  <h3>5a · Documented problems</h3>{items(r.get('documented_problems', []), sev=True)}
  {('<p class="muted">Context, not a finding of this review: author corrections supplied in the folder, used only to identify the final reported values.</p>' + items(corrections)) if corrections else ''}
  <h3>5b · Missing information</h3>{items(r.get('missing_information', []))}
  <h3>6 · Questions for the authors</h3><ol>{qs}</ol>
  <h3>7 · Recommendation</h3><p><b>{e(rec.get('decision'))}</b> ({e(rec.get('confidence'))} confidence). {e(rec.get('rationale'))}</p>
  <p class="foot">{len(r.get('rejected_citations', []))} model-proposed citation(s) failed verification and were removed ·
  review time {e(r.get('seconds'))} s · full data in <code>{e(r['paper_id'])}.json</code></p>
</section>"""


def report_html(reviews: list[dict], col: dict, run_info: dict) -> str:
    tot = {k: 0 for k in VERDICT_CLASS}
    for r in reviews:
        for ev in r.get("evidence", []):
            tot[ev["verdict"]] = tot.get(ev["verdict"], 0) + 1
    n_checks = sum(len(r.get("checks", [])) for r in reviews)
    n_match = sum(1 for r in reviews for c in r.get("checks", []) if c["status"] == "match")
    n_mism = sum(1 for r in reviews for c in r.get("checks", []) if c["status"] == "mismatch")
    n_rej = sum(len(r.get("rejected_citations", [])) for r in reviews)

    nav = "".join(
        f'<a href="#p-{e(r["paper_id"])}"><span class="dot {REC_CLASS.get(r.get("recommendation", {}).get("decision"), "na")}"></span>'
        f'{e(r["paper_id"])}</a>' for r in reviews)
    table = "".join(
        f"<tr><td><a href='#p-{e(r['paper_id'])}'>{e(r['paper_id'])}</a></td>"
        + "".join(f"<td>{sum(1 for ev in r.get('evidence', []) if ev['verdict'] == v)}</td>" for v in VERDICT_CLASS)
        + f"<td>{sum(1 for c in r.get('checks', []) if c['status'] == 'match')}/{len(r.get('checks', []))}</td>"
        + f"<td><span class='chip {REC_CLASS.get(r.get('recommendation', {}).get('decision'), 'na')}'>"
        + f"{e(r.get('recommendation', {}).get('decision'))}</span></td></tr>" for r in reviews)

    def col_items(key):
        lst = col.get(key) or []
        if not lst:
            return '<p class="muted">None found.</p>'
        return "".join(f"""<div class="item">{e(x.get('text'))}{(' <span class="muted">(' + e(', '.join(x.get('papers', []))) + ')</span>') if x.get('papers') else ''}
{('<details class="mini"><summary>sources</summary>' + cites_html(x.get('citations')) + '</details>') if x.get('citations') else ''}</div>""" for x in lst)

    shared = "".join("<li>" + ", ".join(f"<code>{e(f['paper_id'])}/{e(f['file'])}</code>" for f in s["files"]) + "</li>"
                     for s in col.get("shared_files", []))
    usage = run_info.get("usage") or {}
    links = col.get("candidate_links") or []
    links_html = ("<p>Links detected automatically (before the model's review):</p><ul>" + "".join(
        f"<li>{e(l.get('type'))}: " + ", ".join(f"<code>{e(x)}</code>" for x in l.get("items", []))
        + (f" <span class='muted'>(shared terms: {e(', '.join(l.get('shared_terms', [])))})</span>" if l.get("shared_terms") else "")
        + "</li>" for l in links) + "</ul>") if links else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Evidence Tracer — review report</title>
<style>
:root{{--ink:#17212b;--muted:#64707d;--line:#e3e7ec;--bg:#f6f7f9;--card:#fff;--ok:#1d7a4c;--part:#a86a00;--warn:#c2540a;--bad:#b42318;--na:#6b7280;--accent:#2647b3}}
*{{box-sizing:border-box}} body{{margin:0;font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;color:var(--ink);background:var(--bg)}}
header{{background:#0f1b3d;color:#fff;padding:28px 32px}} header h1{{margin:0 0 4px;font-size:24px;letter-spacing:-.01em}}
header p{{margin:0;color:#b9c3dd}} .layout{{display:grid;grid-template-columns:250px 1fr;gap:24px;max-width:1280px;margin:0 auto;padding:24px}}
nav{{position:sticky;top:16px;align-self:start;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}}
nav a{{display:flex;gap:8px;align-items:center;padding:7px 8px;border-radius:8px;color:var(--ink);text-decoration:none;font-size:13px;overflow-wrap:anywhere}}
nav a:hover{{background:var(--bg)}} .dot{{width:9px;height:9px;border-radius:50%;flex:none;background:var(--na)}}
main>section,.panel{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:24px 28px;margin-bottom:24px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:16px 0}}
.kpi{{border:1px solid var(--line);border-radius:10px;padding:12px 14px}} .kpi b{{display:block;font-size:24px}} .kpi span{{color:var(--muted);font-size:13px}}
h2{{margin:2px 0 0;font-size:20px;line-height:1.3}} h3{{margin:26px 0 10px;font-size:15px;text-transform:uppercase;letter-spacing:.04em;color:var(--accent)}}
h4,h5{{margin:14px 0 6px}} h5{{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}}
.phead{{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;border-bottom:1px solid var(--line);padding-bottom:14px}}
.pid{{margin:0;color:var(--muted);font-size:12px;font-family:ui-monospace,Menlo,monospace}}
.rec{{text-align:right;border-radius:10px;padding:8px 14px;color:#fff;min-width:150px}} .rec span{{display:block;font-weight:700}} .rec small{{opacity:.85}}
.rec.ok{{background:var(--ok)}} .rec.part{{background:var(--part)}} .rec.warn{{background:var(--warn)}} .rec.bad{{background:var(--bad)}} .rec.na{{background:var(--na)}}
.chip{{display:inline-block;border-radius:999px;padding:2px 10px;font-size:12px;font-weight:600;color:#fff;white-space:nowrap}}
.ok{{background:var(--ok)}} .part{{background:var(--part)}} .warn{{background:var(--warn)}} .bad{{background:var(--bad)}} .na{{background:var(--na)}}
details.claim{{border:1px solid var(--line);border-radius:10px;margin:8px 0}} details.claim>summary{{cursor:pointer;padding:10px 12px;display:flex;gap:10px;align-items:baseline;list-style:none}}
details.claim>summary::-webkit-details-marker{{display:none}} details.claim[open]>summary{{border-bottom:1px solid var(--line);background:#fafbfc}}
.cid{{font-weight:700;color:var(--muted);min-width:26px}} .ctext{{flex:1}} .body{{padding:4px 16px 12px}}
ul.cites{{list-style:none;padding:0;margin:6px 0}} ul.cites li{{margin:6px 0}} code{{font:12px ui-monospace,Menlo,monospace;background:#eef1f6;border-radius:5px;padding:1px 5px}}
blockquote{{margin:4px 0 0;padding:6px 10px;border-left:3px solid #c9d3ea;background:#f7f9fd;color:#334;font-size:13.5px}}
table{{width:100%;border-collapse:collapse;font-size:13.5px}} th,td{{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line)}} th{{color:var(--muted);font-weight:600}}
table.checks td:nth-child(3),table.checks td:nth-child(4){{font-family:ui-monospace,Menlo,monospace;font-size:12px;max-width:180px;word-break:break-word}}
details.mini summary{{cursor:pointer;color:var(--accent);font-size:12.5px;margin-top:4px}} pre{{white-space:pre-wrap;background:#0f172a;color:#e2e8f0;padding:10px;border-radius:8px;font-size:12px;overflow:auto}}
.item{{border-left:3px solid var(--line);padding:4px 0 4px 12px;margin:8px 0}} .sev{{font-size:11px;text-transform:uppercase;font-weight:700;color:var(--warn)}}
.kv{{margin:1px 0}} .kv .k{{color:var(--muted)}} .kv .k:after{{content:":"}}
.note{{font-size:13px;color:var(--part);margin:6px 0}} .muted{{color:var(--muted)}} .tag{{font-size:11px;color:var(--part)}}
.warnbox{{background:#fff4e5;border:1px solid #f5c77e;border-radius:8px;padding:8px 12px;font-size:13px}} .foot{{color:var(--muted);font-size:12.5px;border-top:1px solid var(--line);padding-top:10px;margin-top:22px}}
@media (max-width:860px){{.layout{{grid-template-columns:1fr}} nav{{position:static}} .phead{{flex-direction:column}} .rec{{text-align:left}}}}
@media print{{nav{{display:none}} .layout{{display:block}} details{{open:true}}}}
</style></head><body>
<header><h1>Evidence Tracer — review report</h1>
<p>{len(reviews)} papers · model {e(run_info.get('provider'))} / {e(run_info.get('model'))} · run time {e(run_info.get('wall_time_seconds'))} s ·
estimated cost USD {e(run_info.get('estimated_cost_usd'))}
(per paper: {e(run_info.get('wall_time_seconds_per_paper'))} s, USD {e(run_info.get('estimated_cost_usd_per_paper'))}) · {e(run_info.get('finished_utc'))}</p></header>
<div class="layout"><nav><a href="#collection"><b>Collection summary</b></a>{nav}</nav><main>
<section id="collection"><h2>Collection summary</h2>
<p class="muted">How to read this report: every claim has one of the rubric's verdicts (green Verified, red Contradicted,
grey Cannot be assessed). Open a claim to see where the paper makes it and the evidence behind the verdict.
Every location shown was checked automatically against the source files; citations that could not be found were removed.
The "Data and code check" table compares what the system recomputed with what the authors reported.</p>
<div class="kpis">
<div class="kpi"><b>{sum(tot.values())}</b><span>claims reviewed</span></div>
<div class="kpi"><b style="color:var(--ok)">{tot['Verified']}</b><span>verified</span></div>
<div class="kpi"><b style="color:var(--bad)">{tot['Contradicted']}</b><span>contradicted</span></div>
<div class="kpi"><b style="color:var(--na)">{tot['Cannot be assessed']}</b><span>cannot be assessed</span></div>
<div class="kpi"><b>{n_match}/{n_checks}</b><span>analysis checks reproduced ({n_mism} not reproduced)</span></div>
<div class="kpi"><b>{n_rej}</b><span>unverifiable citations removed</span></div>
</div>
<p>{e(col.get('overview'))}</p>
<table><thead><tr><th>Paper</th><th>Verified</th><th>Contradicted</th><th>Cannot be assessed</th><th>Checks reproduced</th><th>Recommendation</th></tr></thead><tbody>{table}</tbody></table>
<h3>Conflicting findings across papers</h3>{col_items('conflicting_findings')}
<h3>Studies that share data</h3>{col_items('shared_data')}
{('<p>Identical files across paper folders (same SHA-256):</p><ul>' + shared + '</ul>') if shared else ''}
{links_html}
<h3>Further evidence needed</h3>{col_items('further_evidence')}
<p class="foot">Tokens: {e(usage.get('input_tokens'))} in / {e(usage.get('output_tokens'))} out · model calls {e(usage.get('calls'))} (+{e(usage.get('cached_calls'))} cached)</p>
</section>
{''.join(paper_html(r) for r in reviews)}
</main></div></body></html>"""
