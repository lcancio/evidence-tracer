# Evidence Tracer

**An AI reviewer that re-checks scientific papers against their own data and never cites what it cannot find.**

**Video:** https://youtu.be/outbi6ctINE

> **Resumen en español.** Evidence Tracer revisa cada artículo de una colección: lee el PDF, los suplementos, los
> datos y el código; extrae las afirmaciones principales; rehace con código los cálculos que los datos permiten y los
> compara con lo que reportan los autores; y escribe un dictamen por artículo en el que cada hallazgo apunta a una
> ubicación exacta (página, fila o línea) **verificada automáticamente contra los archivos**. Las citas que no se
> pueden comprobar se eliminan, y si no hay evidencia el sistema dice "Cannot be assessed" en lugar de inventarla.
> Se ejecuta con un solo comando y genera, además de los dictámenes, un informe web (`output/report.html`).

Built for the AI Robotix Hackathon (Kaggle, December 2026). For each paper in a collection, Evidence Tracer reads the
paper, its supplements and its data/code, redoes the analysis it can, compares its numbers with the authors' numbers,
and writes a review dossier in which every finding points to an exact, machine-verified location.

## For the judges

| What | Value |
|---|---|
| API key variable | `GEMINI_API_KEY` (default provider). Alternative: `ANTHROPIC_API_KEY` with `--provider anthropic` |
| Model | `gemini-3.7-flash` (fallbacks `gemini-3.6-flash`, `gemini-3.5-flash` only if it is overloaded) |
| Command | `python run.py <paper folder> --out output` for one paper, or `python run.py --collection <folder with one sub-folder per paper> --out output` for a collection |
| Main output | `output/report.html` (all dossiers) + one `.md`/`.json` dossier per paper + `collection_summary.md` |
| Internet | Needed for the model API and to download open resources the paper cites (GitHub, Zenodo, Figshare, direct data links). `--no-fetch` turns downloads off; `git` is used as a fallback for GitHub if the API is unreachable |
| Measured time / cost | One paper on its own: 2–5 min (median 3.4 min), ≈ USD 0.20. A collection runs papers in parallel: 5.6 min and USD 0.98 for the 5-paper starter collection (see Run details) |

**Rules 5a–5b.** The evidence is the files in each paper's folder plus the data and code resources that the paper
itself cites (rule 5a-ii); the system never searches the web and never fetches reviews, commentaries or other
assessments of the paper.
An author correction supplied in the folder is used to know which value is final and is shown as context;
every documented problem comes from the system's own comparison of the paper, its tables, data and code. No keys are stored in this repository. The system works for any paper folder in the competition format
(`paper.pdf`, optional `data/`, `supplements/`, code and README) from any scientific field; it reads PDF, CSV/TSV,
Excel, R data, Word (.docx), text and code files.

## Quick start (one command)

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...               # or: export ANTHROPIC_API_KEY=... (the provider is chosen from the key that is set)
python run.py --collection path/to/AI_Robotix_Hackathon_Papers --out output
```

To review a single paper, pass its folder instead: `python run.py path/to/01_Meigs_2008_Type_2_Diabetes --out output`
(the collection-summary step is skipped, saving one model call).

Then open `output/report.html` in any browser. Python 3.9+ is supported (3.10+ recommended: on 3.9 the optional
`pyreadr` package for R `.rda` files is skipped and those files are reported as unreadable).

Output (in `output/`):

| File | Content |
|---|---|
| `<paper_id>.md` | Human-readable review dossier |
| `<paper_id>.json` | Same dossier, structured, including every check's code and every rejected citation |
| `collection_summary.md/.json` | Cross-paper summary and run details (time, tokens, cost) |
| `report.html` | **Start here.** One self-contained page with every dossier: colour-coded verdicts, expandable citations, and a "computed vs. reported" table for every analysis check |

Other options: `--provider gemini`, `--model <id>`, `--workers 5` (papers in parallel), `--no-cache`, `--no-fetch`,
`--offline` (no model: still produces a valid dossier for every paper, with every claim marked *Cannot be assessed*).
No web search or external retrieval is used: the only evidence is the supplied collection.

## How it works

```
paper folder ──► 1 INGEST (+ cited resources) ──► 2 CLAIMS ──► 3 REPRODUCE ──► 4 ASSESS ──► 5 VERIFY CITATIONS ──► 6 DOSSIER
                                                                                    │
all dossiers ─────────────────────────────────────────────────────────► 7 COLLECTION SUMMARY
```

1. **Ingest** (`tracer/ingest.py`). Every file in the folder is read and fingerprinted (SHA-256): PDFs page by page,
   CSV/Excel sheets and R `.rda` objects as raw rows, code and documentation line by line. Each item keeps a stable
   locator: `paper.pdf, p. 4` · `data/x.csv, row 5, column 'n'` · `code/a.R, line 42`.
1b. **Resources the paper cites** (`tracer/cited.py`, rule 5a-ii). The paper and its folder are scanned for data
   accessions and repositories (dbGaP, EGA, Synapse, GEO, SRA/ENA, ArrayExpress, PRIDE, Zenodo, Figshare, Dryad,
   OSF, GitHub, GitLab, direct data-file links), each with a verified location. Controlled-access studies are
   reported as such; open repositories are downloaded in the background while the claims are extracted (code and
   data files only, ≤10–25 MB each, ≤60 MB and 75 s per paper; the authors' input data before their result files)
   and become evidence under `cited/…`, usable by the analysis checks and citable like any other file. Example:
   the CancerSEEK folder cites the authors' GitHub repository; the system downloads their R scripts and protein
   datasets (25 files, ~11 s) while skipping 17 MB result dumps.
2. **Claims** (`prompts.CLAIMS`). The model reads the paper, supplements and published corrections and lists the 4–8
   main claims with their reported values and verbatim quotes.
3. **Reproduce** (`tracer/reproduce.py`). The model writes up to 10 short Python checks that recompute reported
   results from the data (*reproduction*) or re-verify the paper's own arithmetic (*consistency*: percentages,
   totals, frequencies, CIs, abstract vs. tables, effect of corrections). Each check runs in an isolated process
   with a 90 s limit and returns computed vs. reported values. Failed checks get one automatic repair round.
4. **Assess** (`prompts.ASSESS`). With the paper, data previews and check results, the model gives each claim a
   verdict using the rubric's labels (**Verified / Contradicted / Cannot be assessed**) and its basis, and lists
   documented problems separately from missing information, questions and a recommendation.
5. **Verify citations** (`tracer/citations.py`) — the anti-fabrication layer. Every citation is checked against the
   files: a PDF quote must appear on the cited page (exact match after normalising whitespace, hyphenation and
   symbols, or a ≥93 % fuzzy match in which **every number must match exactly**); a table citation must find the
   value in the cited row. Wrong pages/rows are corrected; anything not found is **removed** and logged in
   `rejected_citations`.
6. **Safety rules** (`tracer/review.py`).
   * A claim left with no verified citation becomes *Cannot be assessed*.
   * A claim marked *Verified* whose recomputation failed becomes *Cannot be assessed* (mixed evidence), with a note.
   * A documented problem with no verified citation is dropped.
   * A check whose computed value equals the reported one, or rounds to it at the authors' precision
     (74.7 % vs. "75 %"), is counted as reproduced even if the model's own code flagged it.
   * A check that finds nothing (0 items, empty table) while the paper reports a value is marked *inconclusive*,
     not counted against the authors.
   * A paper with documented problems or non-reproduced checks is never recommended for *Accept*.
   * If any model step fails, a fallback dossier is still written (a missing dossier scores zero).
   * If the main model is overloaded, calls switch automatically to fallback models of the same provider.
7. **Collection summary**. Before asking the model, the system looks for links between papers on its own:
   identical files (SHA-256), identical table content saved under other names (order-insensitive fingerprints,
   computed in the background while papers are reviewed) and overlapping dataset/cohort names. The model then
   compares the papers pairwise and summarises conflicting findings, shared data and further evidence needed,
   with verified citations.

All prompts are in [`tracer/prompts.py`](tracer/prompts.py). Model answers are cached in `.cache/llm/` (keyed by
model + prompt), so re-runs are reproducible and free.

## Dossier structure

1. Summary (≤150 words) · 2. Main claims · 3. Evidence check (verdict + basis + citations per claim) ·
4. Data and code check (verified / failed / inconclusive / could not be run / not verifiable with supplied material,
plus the resources the paper cites and what happened to each) ·
5. Reporting gaps (5a documented problems, 5b missing information) · 6. Questions for the authors ·
7. Recommendation with confidence.

## Run details

Reference run: starter collection (5 papers, 38 files), clean run without cache, MacBook Pro, Python 3.9,
9 December 2026, with downloads of cited resources enabled.

| Item | Value |
|---|---|
| Main model | `gemini-3.7-flash` (Google Gemini API, paid tier) |
| Fallback models | `gemini-3.6-flash`, `gemini-3.5-flash` (used only when the main model is overloaded; 0 of 20 calls in this run) |
| Model calls | 20 (≈4 per paper + 1 collection summary) |
| Tokens | 595,427 input / 141,512 output, of which 85,157 are the model's internal "thinking" tokens (billed as output) |
| Cited resources | 7 found across the 5 papers; the CancerSEEK authors' GitHub repository downloaded (25 code and data files); dbGaP and Synapse studies reported as controlled access; one third-party tool repository listed, not downloaded |
| Time per collection | **5.6 min** (336 s wall time; papers are reviewed in parallel) |
| Time per paper | **2–5 min (median 3.4 min) when one paper is reviewed on its own**; ≈ 67 s per paper when a collection is reviewed, because papers run in parallel |
| Cost per collection | **≈ USD 0.98** at Google's listed price for `gemini-3.7-flash` (USD 0.75 / 3.75 per million input / output tokens through 31 Dec 2026) |
| Cost per paper | **≈ USD 0.20** |
| Results | 29 claims: 27 Verified, 1 Contradicted, 1 Cannot be assessed; 33 of 35 data checks reproduced; 3 unverifiable citations removed |
| Hardware | Any laptop; no GPU needed |

Across our clean test runs the collection took 3.8 to 9.0 minutes, depending mostly on the provider's load.
During an overload episode it took 10.5 min before the automatic fallback models were added, and in another run a
single stalled call took 6 min; since then every call is capped at 4 min and then retried or sent to a fallback
model. `collection_summary.json → run` records the exact models, calls, tokens (including thinking tokens), wall time
and estimated cost of every run. Early versions of the system counted only visible output tokens and under-estimated
cost; comparing with the actual billing of our account revealed it and the accounting was fixed.

## Documented failure: footnote rows counted as patients

**What happened.** CancerSEEK (paper 02) states that plasma and tumour mutations matched in "138 (90%) of these 153
cases (table S7)". In our first two runs the check written by the model counted every row of Table S7 that had a
value in the first column and obtained 154 and then 155 cases. It flagged a mismatch, the claim was downgraded to
*Partially supported* (the label set used before the organisers aligned it with the rubric), and the dossier listed a "denominator discrepancy" as a documented problem.

**Why.** The sheet ends with footnote lines (e.g. "*Coordinates refer to the human reference genome…") stored in
the same first column as the patient IDs. The check treated those lines as patients. The citation verifier could not
catch it: every cell it cited really existed. The error was in the analysis, not in the citations.

**Consequence.** A correct statement by the authors was reported as an error, which is the most harmful kind of
mistake for a reviewer.

**Fix, in two steps.** First we told the model, in the analysis prompt, to exclude title, blank and footnote rows.
The next clean run counted 153 cases and rated the claim as confirmed, but the run after that counted 154 again:
an instruction to the model is not a guarantee. So the fix moved into the code: the `load()` function that every
check uses now removes empty rows and footnote rows (a row whose only content is a phrase such as "*Coordinates refer
to…" or "NA: Not applicable") before the model's code sees the table, while keeping the original row numbers for
citations. Single-token cells (IDs, gene symbols in one-column lists) are always kept, and a unit test
(`tests/test_table_cleaning.py`) locks this behaviour; on the starter collection the filter removes only notes and
blank rows. With the same
check code that had produced the error, the system now finds 153 cases. A later run showed a second path to the
same mistake (the model read the sheet as raw rows, bypassing the filter), so raw reads now also drop the block of
notes after the last data row, without moving any earlier row. Two related safeguards were added at the same
time: a check whose result equals the reported value (or rounds to it) is counted as reproduced even if the model's
own code flagged it, and a check that finds nothing (0 items) is marked *inconclusive* instead of being held against
the authors.

**Lesson.** Rules that matter for correctness belong in deterministic code, not only in prompts.

**What remains.** Which numbers get checked still varies between runs (the model chooses up to 12 checks per paper),
so a discrepancy found in one run may not be examined in the next. For example, the CancerSEEK text reports that two
mutations were found in 47% of 805 primary cancers, while Table S2 gives 217 tumours with exactly two (27%) and 280
with two or more (34.8%); this was detected in two of five runs. The analysis prompt now asks the model to cover every
recomputable number in the Abstract and Results, but coverage is not guaranteed.

## Known limitations

* Figures are read through their captions and the text that describes them; figure images are not analysed.
* Supplied or downloaded analysis code is read and cited, and the model writes its own Python re-analysis, but the
  authors' scripts are not executed (R and other languages may not be installed on the judging machine).
* Large public archives (GEO, SRA, ArrayExpress raw data) are identified and cited but not downloaded, and
  controlled-access studies (dbGaP, EGA, most Synapse data) cannot be obtained; claims that need them are marked
  *Cannot be assessed* with the resource named.
* Image-only PDFs without a text layer are not OCR-ed; such a paper gets a fallback dossier marked *Cannot be assessed*.
* Checks are capped at 10 per paper to keep time and cost predictable.

## Tests

```bash
COLLECTION=path/to/AI_Robotix_Hackathon_Papers python tests/test_safety_rules.py
python tests/test_table_cleaning.py
COLLECTION=path/to/AI_Robotix_Hackathon_Papers python tests/test_folder_forms.py
COLLECTION=path/to/AI_Robotix_Hackathon_Papers python tests/test_cited_resources.py
```
Runs the whole pipeline with a simulated model that proposes fabricated quotes, a wrong table row, a failing check and
an unsupported verdict, and asserts that the safety rules catch all of them. No API key needed.

## Security note

Analysis checks are code written by the model. They run in a separate Python process (`-I` isolated mode), inside a
temporary folder, with a time limit. Run the system on collections you trust.

## Disclosure

* Models: `gemini-3.7-flash` (Google Gemini API) by default, with automatic fallback to `gemini-3.6-flash` and
  `gemini-3.5-flash` only when the main model is overloaded; optional Anthropic provider (`claude-sonnet-5-5`,
  fallback `claude-haiku-5-5`). Reasoning effort is set per step (low for extraction, medium for analysis).
* Libraries (all under OSI-approved licenses that allow commercial use): pandas, numpy, scipy, statsmodels,
  scikit-learn (BSD); lifelines, openpyxl, rapidfuzz, anthropic, python-docx (MIT); xlrd (BSD); google-genai
  (Apache-2.0); PyMuPDF and pyreadr (AGPL-3.0). See `requirements.txt`.
* External data: none of our own. Resources downloaded at run time are only those the reviewed paper cites.
* No external data is used. No code from other participants was reused.
* AI assistance: parts of this code were written with the help of an AI coding assistant (Claude, Anthropic),
  under the author's direction and review.

## License

MIT (see `LICENSE`).
