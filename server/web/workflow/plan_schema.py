"""JSON Schema for planning model replies — mirrors strict pydantic checks for Structured Outputs.

OpenAI strict mode forbids free-form object maps, so constraints/evidence use name+value arrays
on the wire; coerce_wire_draft() converts them back to the dict shape ModelDraft expects.
"""
from __future__ import annotations

VARIABLE = {
    "type": "string",
    "pattern": r"^[A-Za-z][A-Za-z0-9_]{0,39}$",
    "description": "标识符；边界极值须带 edge_ 前缀，不能用 random。",
}
NOTE = {"type": "string", "minLength": 1, "maxLength": 300}
COUNT = {"type": "integer", "minimum": 1, "maximum": 200}
COVERAGE = {"type": "string", "enum": ["small", "boundary", "random", "stress"]}
EVIDENCE_FIELD = {
    "type": "string",
    "enum": ["statement", "input_description", "output_description", "goal", "note"],
}

_INTEGER_CONSTRAINT = {
    "type": "object",
    "properties": {
        "name": VARIABLE,
        "type": {"type": "string", "enum": ["int", "long"]},
        "min": {"type": "integer"},
        "max": {"type": "integer"},
    },
    "required": ["name", "type", "min", "max"],
    "additionalProperties": False,
}
_DOUBLE_CONSTRAINT = {
    "type": "object",
    "properties": {
        "name": VARIABLE,
        "type": {"type": "string", "const": "double"},
        "min": {"type": "number"},
        "max": {"type": "number"},
        "decimals": {"type": "integer", "minimum": 0, "maximum": 18},
    },
    "required": ["name", "type", "min", "max", "decimals"],
    "additionalProperties": False,
}
_STRING_CONSTRAINT = {
    "type": "object",
    "properties": {
        "name": VARIABLE,
        "type": {"type": "string", "const": "string"},
        "min": {"type": "integer", "minimum": 0},
        "max": {"type": "integer", "minimum": 0},
    },
    "required": ["name", "type", "min", "max"],
    "additionalProperties": False,
}

_PLAN = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "const": "plan"},
        "allocation": {
            "type": "object",
            "properties": {
                "total_files": COUNT,
                "allocations": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 4,
                    "items": {
                        "type": "object",
                        "properties": {
                            "category": COVERAGE,
                            "count": COUNT,
                        },
                        "required": ["category", "count"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["total_files", "allocations"],
            "additionalProperties": False,
        },
        "constraints": {
            "type": "array",
            "minItems": 1,
            "maxItems": 32,
            "items": {"anyOf": [_INTEGER_CONSTRAINT, _DOUBLE_CONSTRAINT, _STRING_CONSTRAINT]},
        },
        "edge_cases": {
            "type": "array",
            "maxItems": 24,
            "items": VARIABLE,
        },
        "special_constraints": {
            "type": "array",
            "maxItems": 16,
            "items": NOTE,
        },
        "evidence": {
            "type": "array",
            "minItems": 1,
            "maxItems": 32,
            "items": {
                "type": "object",
                "properties": {
                    "name": VARIABLE,
                    "field": EVIDENCE_FIELD,
                    "quote": NOTE,
                },
                "required": ["name", "field", "quote"],
                "additionalProperties": False,
            },
        },
        "remarks": {
            "type": "array",
            "maxItems": 6,
            "items": NOTE,
        },
    },
    "required": [
        "kind", "allocation", "constraints", "edge_cases",
        "special_constraints", "evidence", "remarks",
    ],
    "additionalProperties": False,
}

_BLOCKED = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "const": "blocked"},
        "questions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 6,
            "items": NOTE,
        },
    },
    "required": ["kind", "questions"],
    "additionalProperties": False,
}

# Root anyOf is supported by OpenAI Structured Outputs for discriminated replies.
MODEL_DRAFT_SCHEMA: dict = {
    "anyOf": [_PLAN, _BLOCKED],
}

MODEL_DRAFT_FORMAT = {
    "type": "json_schema",
    "name": "planning_draft",
    "strict": True,
    "schema": MODEL_DRAFT_SCHEMA,
}

CHAT_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "planning_draft",
        "strict": True,
        "schema": MODEL_DRAFT_SCHEMA,
    },
}


def coerce_wire_draft(payload: object) -> object:
    """Accept schema array wire form or legacy dict form; normalize to ModelDraft shape."""
    if not isinstance(payload, dict) or payload.get("kind") != "plan":
        return payload
    out = dict(payload)

    constraints = out.get("constraints")
    if isinstance(constraints, list):
        mapped: dict = {}
        for item in constraints:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            mapped[name.strip()] = {key: value for key, value in item.items() if key != "name"}
        out["constraints"] = mapped

    evidence = out.get("evidence")
    if isinstance(evidence, list):
        mapped_ev: dict = {}
        for item in evidence:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            field = item.get("field")
            quote = item.get("quote")
            if isinstance(field, str) and isinstance(quote, str):
                mapped_ev[name.strip()] = {"field": field, "quote": quote}
        out["evidence"] = mapped_ev

    return out
