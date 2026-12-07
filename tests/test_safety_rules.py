"""Offline test of the safety rules with a simulated model (no API key needed).
Run:  COLLECTION=path/to/AI_Robotix_Hackathon_Papers python tests/test_safety_rules.py"""
import os, sys, json; sys.path.insert(0, ".")
COLLECTION = os.environ.get("COLLECTION", "data/AI_Robotix_Hackathon_Papers")
from pathlib import Path
from tracer.ingest import load_paper
from tracer.review import review_paper, review_collection
from tracer.dossier import paper_markdown, collection_markdown

class Mock:
    provider, model = "mock", "mock"
    usage = {}
    def cost(self): return 0
    def json(self, system, prompt, max_tokens=0, label="", effort=None):
        if label.endswith(":claims"):
            return {"title": "APOE high-avidity binding to beta-amyloid", "summary": "word " * 200,
              "claims": [
                {"id": "C1", "claim": "APOE e4 allele frequency is higher in familial AD than controls.",
                 "citations": [{"file": "paper.pdf", "page": 1, "quote": "The gene for apolipo- protein E is located on chromosome 19q13.2"},
                               {"file": "paper.pdf", "page": 3, "quote": "this sentence was invented by the model and does not exist"}]},
                {"id": "C2", "claim": "Invented claim with only fake evidence",
                 "citations": [{"file": "paper.pdf", "page": 2, "quote": "apoE4 cures Alzheimer disease in every single patient tested"}]}],
              "corrections": [], "datasets_used": [{"name": "Duke families", "citations": []}]}
        if label.endswith(":plan"):
            return {"checks": [
                {"id": "K1", "claim_id": "C1", "kind": "consistency", "description": "E4 freq sums",
                 "code": "df=load('data/table_1_allele_frequencies.csv', header=0)\nv=float(df.loc[df.allele=='E4','familial_alzheimers_frequency'].iloc[0])\nresult={'computed':v,'reported':0.52,'match':abs(v-0.52)<0.005}\ncitations=[{'file':'data/table_1_allele_frequencies.csv','row':4,'column':'familial_alzheimers_frequency','value':'0.52'}]"},
                {"id": "K2", "claim_id": "C1", "kind": "reproduction", "description": "deliberate mismatch",
                 "code": "result={'computed':0.40,'reported':0.52,'match':False,'detail':'test'}"},
                {"id": "K3", "claim_id": "C1", "kind": "reproduction", "description": "broken then repaired",
                 "code": "df=load('data/missing.csv')"}],
              "not_runnable": [{"claim_id": "C2", "reason": "binding assay raw data not supplied"}]}
        if label.endswith(":repair"):
            return {"checks": [{"id": "K3", "claim_id": "C1", "kind": "reproduction", "description": "repaired",
                                "code": "df=load('data/table_1_allele_frequencies.csv', header=0)\nresult={'computed':int(df.familial_alzheimers_chromosomes.iloc[0]),'reported':166,'match':True}"}]}
        if label.endswith(":assess"):
            return {"evidence": [{"claim_id": "C1", "verdict": "Verified", "basis": "reproduced from data", "rationale": "ok",
                                  "citations": [{"file": "data/table_1_allele_frequencies.csv", "row": 9, "value": "0.52"}]},
                                 {"claim_id": "C2", "verdict": "Verified", "rationale": "made up",
                                  "citations": [{"file": "paper.pdf", "page": 2, "quote": "totally fabricated supporting sentence here"}]}],
                    "documented_problems": [{"text": "fake problem", "severity": "major", "citations": [{"file": "paper.pdf", "page": 1, "quote": "no such text anywhere in this paper at all"}]}],
                    "missing_information": [{"text": "No raw binding data", "citations": []}],
                    "questions": ["Q1?"], "recommendation": {"decision": "minor revision", "confidence": "medium", "rationale": "r"}}
        return {"overview": "ok", "conflicting_findings": [], "shared_data": [], "further_evidence": []}

p = load_paper(Path(COLLECTION + "/03_Strittmatter_1993_APOE_Alzheimers"))
r = review_paper(p, Mock(), print)
for e in r["evidence"]: print(e["claim_id"], e["verdict"], e["notes"], [c["locator"] for c in e["citations"]])
print("checks:", [(c["id"], c["status"]) for c in r["checks"]])
print("problems kept:", r["documented_problems"]); print("rejected:", len(r["rejected_citations"]))
print("summary words:", len(r["summary"].split())); print("rec:", r["recommendation"])
assert {e["claim_id"]: e["verdict"] for e in r["evidence"]} == {"C1": "Cannot be assessed", "C2": "Cannot be assessed"}
assert r["documented_problems"] == [] and len(r["rejected_citations"]) >= 4
# K2 did not reproduce -> an "Accept"/"minor revision" from the model can never stay "Accept"
assert r["recommendation"]["decision"] != "Accept"
print("ALL SAFETY RULES PASSED")
