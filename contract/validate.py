"""jsonschema helper for the reel_extraction/1.1 contract.

Used by tests. The checker itself lives in ``travelhues_extractor.validate``
so the worker and this folder share one implementation. The schema in
``contract/reel-extractor.schema.json`` is the source copy; the package ships
the same bytes under ``src/travelhues_extractor/data/``.

Run ``python contract/validate.py`` from the repo root to validate the samples.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Allow `python contract/validate.py` without an editable install.
_SRC = Path(__file__).resolve().parents[1] / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from travelhues_extractor.validate import (  # noqa: E402
    check_references,
    schema_errors,
    validate_def,
    validate_extraction,
)

__all__ = [
    "check_references",
    "schema_errors",
    "validate_def",
    "validate_extraction",
]

SAMPLES = Path(__file__).resolve().parent / "samples"


def main() -> int:
    failed = 0
    for name in ("seoul-example.response.json", "DXi265iTnDH.response.json"):
        instance = json.loads((SAMPLES / name).read_text(encoding="utf-8"))
        errors = schema_errors("ReelExtraction", instance)
        errors.extend(check_references(instance))
        print(f"{name}: {len(errors)} errors")
        for err in errors:
            print("  ", err)
            failed += 1
    checks = (
        ("ExtractionRequest", "sample.request.json", False),
        ("JobStatus", "sample.status.json", False),
        ("ExtractorError", "sample.error.json", False),
    )
    for def_name, filename, _many in checks:
        instance = json.loads((SAMPLES / filename).read_text(encoding="utf-8"))
        errors = schema_errors(def_name, instance)
        print(f"{filename}: {len(errors)} errors")
        failed += len(errors)
    events = json.loads((SAMPLES / "sample.events.json").read_text(encoding="utf-8"))
    event_errors = sum(len(schema_errors("JobEvent", event)) for event in events)
    print(f"sample.events.json: {event_errors} errors")
    failed += event_errors
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
