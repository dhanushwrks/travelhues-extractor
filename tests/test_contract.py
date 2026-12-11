"""Schema validation of the shipped 1.1 samples and the packaged copy."""

from __future__ import annotations

import json
from pathlib import Path

from travelhues_extractor.validate import (
    bundled_schema_text,
    check_references,
    load_schema,
    schema_errors,
    validate_extraction,
)

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "contract" / "samples"
CONTRACT_SCHEMA = ROOT / "contract" / "reel-extractor.schema.json"


def test_packaged_schema_matches_contract_copy():
    assert bundled_schema_text() == CONTRACT_SCHEMA.read_text(encoding="utf-8")
    load_schema.cache_clear()
    schema = load_schema()
    assert schema["title"].endswith("v1.1")
    assert schema["$defs"]["ReelExtraction"]["properties"]["schema_version"]["const"] == ("reel_extraction/1.1")


def test_sample_extractions_validate():
    for name in ("seoul-example.response.json", "DXi265iTnDH.response.json"):
        document = json.loads((SAMPLES / name).read_text(encoding="utf-8"))
        assert document["schema_version"] == "reel_extraction/1.1"
        assert "day_map" in document
        assert document["itinerary"]["days"]
        block_ids = [block["id"] for day in document["itinerary"]["days"] for block in day["blocks"]]
        assert block_ids
        assert all(block_id.startswith("b") and block_id[1:].isdigit() for block_id in block_ids)
        validate_extraction(document)


def test_sample_request_status_events_error():
    request = json.loads((SAMPLES / "sample.request.json").read_text(encoding="utf-8"))
    status = json.loads((SAMPLES / "sample.status.json").read_text(encoding="utf-8"))
    error = json.loads((SAMPLES / "sample.error.json").read_text(encoding="utf-8"))
    events = json.loads((SAMPLES / "sample.events.json").read_text(encoding="utf-8"))
    assert schema_errors("ExtractionRequest", request) == []
    assert schema_errors("JobStatus", status) == []
    assert schema_errors("ExtractorError", error) == []
    assert error["code"] == "no_speech"
    for event in events:
        assert schema_errors("JobEvent", event) == []


def test_day_map_confirmation_is_cross_checked():
    document = json.loads((SAMPLES / "DXi265iTnDH.response.json").read_text(encoding="utf-8"))
    assert document["day_map"]["status"] == "needs_confirmation"
    assert document["day_map"]["needs_input"]["reason"] == "day_map_unclear"
    assert check_references(document) == []
    broken = json.loads(json.dumps(document))
    broken["day_map"]["needs_input"] = None
    assert "day_map needs_confirmation without needs_input" in check_references(broken)
