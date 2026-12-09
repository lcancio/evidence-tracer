"""Resources cited by the paper are found, classified and never invented (no network needed).
Run:  COLLECTION=path/to/AI_Robotix_Hackathon_Papers python tests/test_cited_resources.py"""
import os, sys
from pathlib import Path
sys.path.insert(0, ".")
from tracer.ingest import load_paper
from tracer.cited import find_resources, fetch_resources

col = Path(os.environ.get("COLLECTION", "data/AI_Robotix_Hackathon_Papers"))
found = {}
for d in sorted(x for x in col.iterdir() if x.is_dir()):
    res = find_resources(load_paper(d))
    found[d.name[:2]] = {(r["type"], r["id"]) for r in res}
    for r in res:
        assert r["citations"], r                                  # every resource has a verified location
        assert "sciencemag" not in r["id"] and "nejm" not in r["id"]   # journal pages are not data
if "01" in found:
    assert ("dbGaP", "phs000007.v36.p17") in found["01"], found["01"]
if "02" in found:
    assert ("GitHub", "cristomasetti/CancerSEEKv1") in found["02"], found["02"]
if "05" in found:
    assert ("Synapse", "syn18485175") in found["05"], found["05"]

res = [{"type": "dbGaP", "id": "phs000007", "access": "controlled", "status": "listed", "files": [], "note": ""},
       {"type": "GEO", "id": "GSE1", "access": "public-large", "status": "listed", "files": [], "note": ""}]
fetch_resources(res, Path("/tmp/_unused"))
assert res[0]["status"] == "not downloadable" and res[1]["status"] == "listed" and res[1]["note"]
print("CITED RESOURCE TESTS PASSED")
