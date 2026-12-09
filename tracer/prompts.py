"""Prompts. Kept in one file so judges can read every instruction the model receives."""

SYSTEM = """You are a meticulous scientific peer reviewer and reproducibility analyst.
You never invent evidence. Every citation you give must point to material that literally exists
in the files provided: a PDF quote must be copied character by character from the page marked
[[FILE <file> | PAGE <n>]] where it appears; a table citation must name the file, sheet, the 1-based
raw spreadsheet row, the column and the cell value exactly as stored. If you are not sure that a
passage exists, do not cite it. When evidence is unavailable, say the claim cannot be assessed.
Answer with ONE valid JSON object and nothing else."""

CITATION_SPEC = """Citation objects (use the one that fits):
  PDF:   {"file": "paper.pdf", "page": 4, "quote": "verbatim text, 8-40 words, from that single page"}
  Table: {"file": "data/x.csv", "sheet": null, "row": 5, "column": "header name or letter", "value": "cell text"}
  Code/text: {"file": "code/analysis.R", "line": 42, "quote": "verbatim text from that line"}
File paths are relative to the paper folder (e.g. "paper.pdf", "supplements/correction.pdf")."""

CLAIMS = """PAPER FOLDER: {paper_id}

=== MAIN PAPER ===
{paper_text}

=== SUPPLEMENTS AND CORRECTIONS ===
{supplements}

=== FOLDER README / DOCUMENTATION ===
{texts}

TASK
1. Summarize what the paper claims in 150 words or fewer (question, design, sample, main result).
2. List the paper's 4 to 8 MAIN claims (central conclusions, mostly from Abstract and Results).
   Prefer specific, checkable claims with numbers. For each claim give the reported values and
   1-3 citations (ideally one from the Abstract and one from the Results/Table/Figure where the
   number is reported).
3. If the folder contains an author correction or erratum, note only which reported values it changes, so the
   review uses the final values. Its existence is context, not a finding.
4. Name datasets, cohorts or biobanks the study uses (e.g. "Framingham Offspring Study").

{citation_spec}

Return JSON:
{{"title": str,
  "summary": str,
  "claims": [{{"id": "C1", "claim": str, "kind": "quantitative|qualitative",
              "reported_values": [{{"name": str, "value": str, "where": str}}],
              "citations": [citation, ...]}}],
  "corrections": [{{"text": str, "citations": [citation, ...]}}],
  "datasets_used": [{{"name": str, "citations": [citation, ...]}}]}}"""

PLAN = """PAPER FOLDER: {paper_id}

=== CLAIMS TO CHECK ===
{claims}

=== DATA FILES (previews; row r of a sheet == load(file, sheet, header=None).iloc[r-1]) ===
{tables}

=== CODE AND DOCUMENTATION FILES ===
{texts}

=== RESOURCES THE PAPER CITES (data/code repositories; downloaded files are under "cited/...") ===
{resources}

=== MAIN PAPER (for the numbers the authors report) ===
{paper_text}

=== SUPPLEMENTS AND CORRECTIONS ===
{supplements}

TASK
Write Python checks that redo the analysis step by step and compare with what the authors report:
  * "reproduction": recompute a reported result from the data files (counts, percentages,
    frequencies, sensitivities/specificities, AUC/C statistics, odds ratios, survival medians, ...).
  * "consistency": verify the arithmetic of numbers reported in the paper itself (percent = count/total,
    totals add up, frequencies sum to 1, CI contains the estimate, p-value recomputed from counts,
    numbers in Abstract == numbers in Results/Tables, effect of a published correction).
Before writing checks, scan the Abstract, Results, figure legends and the journal summary for EVERY number
that could be recomputed from the supplied tables (counts, percentages, medians, totals, rates). Cover as many
of them as possible: group related numbers from the same table into one check, and compare the same quantity
wherever it appears (Abstract vs Results vs tables vs supplements). Write at most 12 checks, the most
informative first, covering every main claim the data allow.

Code contract (Python 3, runs in a sandbox, no network):
  * `load(file, sheet=None, header=0)` reads a file from the paper folder (CSV/TSV/Excel/R .rda;
    for .rda pass the object name as `sheet`). With the default header=0 the first row holds the column
    names (spreadsheet row r is df.iloc[r-2]); pass header=None for sheets whose first rows are titles
    (then row r is df.iloc[r-1]). Look at the previews to choose, and check column names before use. Libraries: pandas as pd, numpy as np, scipy,
    statsmodels, sklearn, lifelines, pyreadr, math.
  * Set `result = {{"computed": value, "reported": value, "match": True|False|None,
    "tolerance": str, "detail": str}}`. Use a tolerance that matches the reported precision
    (e.g. a value reported as 14% matches 13.5-14.5%). match=None only if comparison is impossible.
  * Set `citations = [...]` with the data cells you used (table citations, value exactly as in the
    cell) and the paper location of the reported number (PDF citation with a verbatim quote).
  * Keep each check short and self-contained. Do not print.
  * Prefer `load(file, sheet, header=<row index of the column names>)`: it removes empty rows and footnote rows
    (a single text cell such as "*Coordinates refer to...") automatically. With header=None only the notes
    after the last data row are removed; exclude any other title, blank or footnote rows yourself.
  * Report how many units your computation covered (rows, individuals, samples) in result["detail"], and compare
    it with the number the claim refers to (e.g. 47 individuals in the table vs 48 in the paper).
  * Compare at the authors' precision: a value reported as 75% matches 74.7%; frequencies reported to two
    decimals may sum to 0.99 or 1.01 because of rounding, which is NOT a discrepancy.

Files downloaded from resources the paper cites can be read like any other file, e.g. load("cited/<path>").
Also list main claims that cannot be checked with the supplied files, and why (name the cited resource when the
data sit in one that could not be obtained, e.g. a controlled-access dbGaP study)
(e.g. participant-level data under controlled access, raw sequencing data not supplied).

{citation_spec}

Return JSON:
{{"checks": [{{"id": "K1", "claim_id": "C1" or null, "kind": "reproduction|consistency",
              "description": str, "code": str}}],
  "not_runnable": [{{"claim_id": str, "reason": str}}]}}"""

REPAIR = """These analysis checks failed with an error. Fix each one, keeping its id, purpose and the code
contract (set `result` and `citations`; use `load(file, sheet=None, header=0)`; header=None for raw rows).

=== DATA FILES (previews) ===
{tables}

=== FAILED CHECKS ===
{failed}

Return JSON: {{"checks": [{{"id": str, "claim_id": str|null, "kind": str, "description": str, "code": str}}]}}"""

ASSESS = """PAPER FOLDER: {paper_id}

=== MAIN PAPER ===
{paper_text}

=== SUPPLEMENTS AND CORRECTIONS ===
{supplements}

=== DATA FILES (previews) ===
{tables}

=== CODE AND DOCUMENTATION FILES ===
{texts}

=== RESOURCES THE PAPER CITES ===
{resources}

=== CLAIMS ===
{claims}

=== RESULTS OF THE CHECKS WE RAN ON THE DATA ===
{checks}

TASK: write the evidence assessment for a peer-review dossier.
Reach your own conclusions from the evidence. Do not rely on other people's assessments of the paper (peer reviews,
commentaries, corrections, retraction notices, replication studies or re-analyses) as findings. If the folder
includes an author correction, you may use it only to know which reported value is final; every documented problem
must come from your own comparison of the paper, its tables, data and code.
1. For EVERY claim give exactly one of the three verdicts used by the competition rubric:
   - "Verified": the evidence in the supplied material (methods, results, tables/figures, data and, when
     available, our checks) confirms the claim, including its numbers.
   - "Contradicted": the evidence disagrees with the claim or a material part of it (e.g. our recomputation
     gives a different value, numbers conflict between sections, the data do not support the stated effect).
   - "Cannot be assessed": the evidence needed is not in the supplied material, or it is mixed/insufficient
     (when it sits in a cited resource that could not be obtained, e.g. controlled access, name that resource).
   If a recomputation covers fewer units than the claim (e.g. a supplementary table lists 47 of the 48
   individuals), a different total is NOT a contradiction: report the incomplete table under
   missing_information and use "Cannot be assessed" for that number unless other evidence settles it.
   There is no "partial" verdict: if the core of the claim is confirmed but a detail differs, choose by whether
   the difference is material, and explain the nuance in the rationale (e.g. "Verified; the abstract rounds
   89.6 % to 90 %"). State the basis: "reproduced from data", "consistent with reported results only", or
   "not verifiable with supplied material". Match the strength of your wording to the evidence.
2. Data and code: list what could not be run or verified and why.
3. Reporting gaps, kept in two separate lists:
   - documented_problems: errors or inconsistencies you can point to (state the exact numbers that disagree
     and where each appears). Do NOT report differences explained by rounding, and do NOT report a check whose
     result is implausible (e.g. it found 0 items) as an error by the authors; treat it as inconclusive. (mismatched numbers, overstated
     conclusions, published corrections, methodological flaws visible in the text).
   - missing_information: things not reported that a reader would need (sample details, exact tests,
     data or code availability, multiple-testing correction, ...).
4. 3-6 specific questions for the authors.
5. Recommendation: Accept / Minor revision / Major revision / Reject, with confidence low/medium/high.
   Accept only if no unresolved discrepancy remains. Numerical discrepancies or overstatements that do not
   change the main conclusion -> Minor revision. Problems that undermine a main claim -> Major revision.
   Fatal flaws or fabricated/unsupported core results -> Reject. Lower your confidence when key evidence
   could not be checked.
Every statement in 1-3 needs at least one citation (absence of information may cite the section
where it should have been reported).

{citation_spec}

Return JSON:
{{"evidence": [{{"claim_id": str, "verdict": str, "basis": str, "rationale": str, "citations": [...]}}],
  "not_verified": [{{"text": str, "citations": [...]}}],
  "documented_problems": [{{"text": str, "severity": "major|minor", "citations": [...]}}],
  "missing_information": [{{"text": str, "citations": [...]}}],
  "questions": [str],
  "recommendation": {{"decision": str, "confidence": str, "rationale": str}}}}"""

COLLECTION = """You reviewed a collection of scientific papers. Below is, for each paper, its summary,
claims with verdicts, datasets used, and files shared with other papers (identical checksums).

{digest}

TASK: summarize the collection.
1. conflicting_findings: claims in different papers that contradict or are in tension with each other
   (opposite directions of effect, incompatible estimates for the same quantity, different conclusions
   about the same population or method). Compare the papers pairwise; mention related papers that agree too.
2. shared_data: studies that use the same data, cohort, samples or tables. Use the identical-file checksums,
   the identical-table fingerprints and the dataset-name overlaps listed under "candidate_links".
   Say why it matters (e.g. findings are not independent replications).
3. further_evidence: what additional evidence would resolve the open questions.
4. overview: 3-5 sentences on the overall reliability of the collection.
Cite with {{"paper_id": str, "file": str, "page": int, "quote": str}} using quotes that appear in the
claim citations above (copy them exactly). Say "none found" rather than inventing a conflict.

Return JSON:
{{"overview": str,
  "conflicting_findings": [{{"text": str, "papers": [str], "citations": [...]}}],
  "shared_data": [{{"text": str, "papers": [str], "citations": [...]}}],
  "further_evidence": [{{"text": str, "papers": [str]}}]}}"""
