"""Build Stage 1 artifacts independently of the production scripts."""

import hashlib
import json
from pathlib import Path


def stamp_raw(raw: Path) -> Path:
    inputs = [raw.parent / name for name in ("diff.patch", "prompt-r1.md")]
    stamp = Path(f"{raw}.stamp")
    stamp.write_text(
        json.dumps({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in [raw, *inputs]})
    )
    return stamp
