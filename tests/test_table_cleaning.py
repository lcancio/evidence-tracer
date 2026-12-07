"""The table loader used by analysis checks must drop footnotes but never real data.
Run:  python tests/test_table_cleaning.py"""
import math, sys
from pathlib import Path
import pandas as pd
sys.path.insert(0, ".")
src = Path("tracer/reproduce.py").read_text().split("HARNESS = r\'\'\'")[1].split("result = None")[0]
exec(src.replace("DATA_DIR = Path(sys.argv[1])", "DATA_DIR = None"))

nan = float("nan")
df = pd.DataFrame({
    "patient": ["P1", "P2", "P3", nan, "*Coordinates refer to the human reference genome", "NA: Not applicable", nan],
    "type":    ["Lung", "Normal", "Breast", nan, nan, nan, nan],
    "value":   [1, 2, 3, nan, nan, nan, nan]})
out = _drop_notes(df)
assert list(out["patient"]) == ["P1", "P2", "P3"], out
assert list(out.index) == [0, 1, 2]                     # original row labels are kept

genes = pd.DataFrame({"module_a": ["APOE", "TREM2", "CLU", "COX6A1", "COX6C"],
                      "module_b": ["SPI1", "BIN1", nan, nan, nan]})
assert len(_drop_notes(genes)) == 5                     # single-column gene lists are data, not notes
raw = pd.DataFrame([["Table S7. Title", nan, nan], [nan, nan, nan], ["Patient", "Type", "Value"],
                    ["P1", "Lung", 1], ["P2", "Breast", 2], [nan, nan, nan], ["*Coordinates refer to hg19", nan, nan],
                    ["NA: Not applicable", nan, nan]])
out = _drop_trailing_notes(raw)
assert len(out) == 5 and out.iloc[2, 0] == "Patient"     # earlier rows keep their positions
print("TABLE CLEANING TESTS PASSED")
