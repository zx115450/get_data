"""Map legacy Ask purpose choices to Tool suggestions (confirm UX)."""
from __future__ import annotations

from .registry import TOOLS, ToolSpec

PURPOSE_TO_TOOL: dict[str, str] = {
    "start": "enqueue_plan",
    "resume": "enqueue_generation_stage",
    "statement": "patch_materials",
    "input_description": "patch_materials",
    "output_description": "patch_materials",
    "materials": "patch_materials",
}


def suggestion_from_purpose(purpose: str, options: list[dict]) -> dict | None:
    """Build a confirm-card payload from a ChoicesBlock purpose (choices 降级)."""
    name = PURPOSE_TO_TOOL.get(purpose)
    if name is None:
        return None
    spec: ToolSpec | None = TOOLS.get(name)
    if spec is None:
        return None
    args: dict
    if name == "enqueue_plan":
        goal = (options[0].get("value") if options else "") or ""
        args = {"goal": goal}
    elif name == "enqueue_generation_stage":
        entry = (options[0].get("value") if options else "") or ""
        args = {"entry": entry}
    elif name == "patch_materials":
        fields: dict[str, str] = {}
        for option in options:
            field = option.get("field") or (purpose if purpose != "materials" else None)
            value = option.get("value")
            if field in {"statement", "input_description", "output_description"} and isinstance(value, str):
                fields[field] = value
        args = {"fields": fields}
    else:
        return None
    return {
        "name": name,
        "confirm": spec.confirm,
        "side_effect": spec.side_effect,
        "description": spec.description,
        "args": args,
        "purpose": purpose,
    }
