"""The system must accept a single paper folder, a collection folder, or the unzipped archive's parent folder.
Run:  COLLECTION=path/to/AI_Robotix_Hackathon_Papers python tests/test_folder_forms.py"""
import os, sys
from pathlib import Path
sys.path.insert(0, ".")
from tracer.ingest import load_collection

col = Path(os.environ.get("COLLECTION", "data/AI_Robotix_Hackathon_Papers"))
papers = sorted(d for d in col.iterdir() if d.is_dir())
assert len(load_collection(col)) == len(papers)                       # a collection
assert len(load_collection(col.parent)) == len(papers)                # the folder that contains it
for d in papers:                                                       # each single paper folder
    loaded = load_collection(d)
    assert [p.paper_id for p in loaded] == [d.name], (d, [p.paper_id for p in loaded])
print("FOLDER FORM TESTS PASSED")
