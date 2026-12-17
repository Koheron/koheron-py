"""Compare the CTL200 resistance measurement with its target in run.csv."""

import csv
import math
from pathlib import Path
from statistics import fmean


def summarize(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = csv.DictReader(file)
        if not {"rtset_ohm", "rtact_ohm"}.issubset(rows.fieldnames or []):
            raise ValueError("Expected a CTL200 recording.")
        errors = [float(row["rtact_ohm"]) - float(row["rtset_ohm"]) for row in rows]

    if not errors or not all(map(math.isfinite, errors)):
        raise ValueError("Expected finite resistance readings.")
    return (
        f"Samples  {len(errors)}\n"
        f"Mean measured minus target  {fmean(errors):+.2f} Ω\n"
        f"Largest absolute difference  {max(map(abs, errors)):.2f} Ω"
    )


if __name__ == "__main__":
    print(summarize(Path("run.csv")))
