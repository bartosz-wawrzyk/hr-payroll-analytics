"""CSV export in the source-system format (see docs/04_source_data_spec.md, section 1)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd


def write_csv(df: pd.DataFrame, path: Path) -> str:
    """Write `df` as UTF-8 (no BOM), LF, ISO dates, 1/0 booleans, empty string for NULL.

    Returns the SHA-256 of the written file; used to prove that equal seeds give identical output.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    for column in out.columns:
        if out[column].dtype == bool:
            out[column] = out[column].astype(int)
    out.to_csv(path, index=False, encoding="utf-8", lineterminator="\n", na_rep="")
    return hashlib.sha256(path.read_bytes()).hexdigest()
