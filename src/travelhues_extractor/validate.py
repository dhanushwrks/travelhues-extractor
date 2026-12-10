"""Validate documents against the bundled ``reel_extraction/1.1`` schema.

The schema file in this package is a byte copy of ``contract/reel-extractor.schema.json``.
Tests fail if the two diverge. Reference checks (place / activity / block /
mention ids, and a confirmation prompt whenever ``day_map.status`` is
``needs_confirmation``) match the contract's ``_validate_1_1.py`` rules.
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


class ContractError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors[:12]))


def bundled_schema_text() -> str:
    return files("travelhues_extractor").joinpath("data/reel-extractor.schema.json").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def load_schema() -> dict:
    schema = json.loads(bundled_schema_text())
    Draft202012Validator.check_schema(schema)
    return schema


def validator_for(def_name: str | None = None) -> Draft202012Validator:
    """A draft 2020-12 validator. ``def_name`` selects a ``$defs`` entry.

    The document root is ``ReelExtraction``. Named defs cover the request,
    status, event, and error documents in ``contract/samples``.
    """
    schema = load_schema()
    checker = Draft202012Validator.FORMAT_CHECKER
    if def_name is None or def_name == "ReelExtraction":
        return Draft202012Validator(schema, format_checker=checker)
    sub = {
        "$schema": schema["$schema"],
        "$defs": schema["$defs"],
        "$ref": f"#/$defs/{def_name}",
    }
    try:
        Draft202012Validator.check_schema(sub)
    except SchemaError:
        # A $ref-only document still validates instances; check_schema can be
        # stricter than we need when the root is a pointer.
        pass
    return Draft202012Validator(sub, format_checker=checker)


def schema_errors(def_name: str, instance: object) -> list[str]:
    errors = []
    for err in validator_for(def_name).iter_errors(instance):
        path = "/".join(str(part) for part in err.absolute_path)
        loc = f"{def_name}/{path}" if path else def_name
        errors.append(f"{loc}: {err.message}")
    return errors


def check_references(extraction: dict) -> list[str]:
    """Cross-id checks that JSON Schema cannot express."""
    errs: list[str] = []
    places = {place["id"] for place in extraction.get("places") or []}
    activities = {act["id"] for act in extraction.get("activities") or []}
    mentions = {mention["id"] for mention in extraction.get("unresolved_mentions") or []}
    blocks = [
        block for day in (extraction.get("itinerary") or {}).get("days") or [] for block in day.get("blocks") or []
    ]
    block_ids = [block["id"] for block in blocks]
    if len(block_ids) != len(set(block_ids)):
        errs.append("duplicate block ids")
    block_set = set(block_ids)

    for act in extraction.get("activities") or []:
        if act.get("place_id") not in places | {None}:
            errs.append(f"{act.get('id')} bad place")
        if act.get("unresolved_mention_id") not in mentions | {None}:
            errs.append(f"{act.get('id')} bad mention")
        if act.get("place_id") is None and act.get("unresolved_mention_id") is None:
            errs.append(f"{act.get('id')} no place and no mention link")
    for block in blocks:
        if block.get("place_id") not in places | {None}:
            errs.append(f"{block.get('id')} bad place")
        if not set(block.get("activity_ids") or []) <= activities:
            errs.append(f"{block.get('id')} bad activity")
        if block.get("unresolved_mention_id") not in mentions | {None}:
            errs.append(f"{block.get('id')} bad mention")
        if block.get("place_id") is None and block.get("unresolved_mention_id") is None:
            errs.append(f"{block.get('id')} no place and no mention link")
    for mention in extraction.get("unresolved_mentions") or []:
        if not set(mention.get("activity_ids") or []) <= activities:
            errs.append(f"{mention.get('id')} bad activity_ids")
        if not set(mention.get("block_ids") or []) <= block_set:
            errs.append(f"{mention.get('id')} bad block_ids")
        for aid in mention.get("activity_ids") or []:
            act = next(row for row in extraction["activities"] if row["id"] == aid)
            if act.get("unresolved_mention_id") != mention["id"]:
                errs.append(f"{mention['id']}->{aid} not back-linked")
        for bid in mention.get("block_ids") or []:
            block = next(row for row in blocks if row["id"] == bid)
            if block.get("unresolved_mention_id") != mention["id"]:
                errs.append(f"{mention['id']}->{bid} not back-linked")
    groupings = extraction.get("groupings") or {}
    for group in groupings.get("by_day", []) + groupings.get("by_area", []) + groupings.get("by_category", []):
        if not set(group.get("place_ids") or []) <= places:
            errs.append("grouping bad place")
    day_map = extraction.get("day_map") or {}
    if day_map.get("status") == "needs_confirmation" and day_map.get("needs_input") is None:
        errs.append("day_map needs_confirmation without needs_input")
    return errs


def validate_extraction(instance: dict) -> None:
    """Raise ``ContractError`` when ``instance`` is not a valid 1.1 extraction."""
    errors = schema_errors("ReelExtraction", instance)
    if not errors:
        errors.extend(check_references(instance))
    if errors:
        raise ContractError(errors)


def validate_def(def_name: str, instance: object) -> None:
    errors = schema_errors(def_name, instance)
    if errors:
        raise ContractError(errors)
