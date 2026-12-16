"""CSV output shared by the export tools. Library module: prints nothing on its own."""

import csv
from pathlib import Path


def write_csv(path, fields, rows):
    """Write rows (dicts) under a header of fields. Missing keys are blank, extra keys are ignored."""
    with Path(path).open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
