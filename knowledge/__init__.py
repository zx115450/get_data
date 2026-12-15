"""Knowledge entry points. The public Web guides do not initialize local model clients."""
from importlib import import_module

_MODULE_EXPORTS = {
    "few_shots": ("FEW_SHOTS", "KNOWN_PROBLEM_TYPES", "PROBLEM_TYPE_RANGE_HINT", "detect_problem_type",
                  "detected_type", "get_few_shot", "get_few_shot_rag", "normalize_problem_types",
                  "resolve_problem_type_from_range"),
    "few_shots_rag": ("add_job_to_corpus", "delete_corpus_item", "get_corpus_item", "list_corpus_items",
                      "list_data_corpus_files", "merge_corpus_from_data", "merge_corpus_from_file",
                      "retrieve_few_shots", "set_corpus_item_disabled", "sync_templates_from_code"),
    "struct_hints": ("scan_structural_hints", "scan_structural_titles"),
}
_EXPORTS = {name: module for module, names in _MODULE_EXPORTS.items() for name in names}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module("." + _EXPORTS[name], __name__), name)
    globals()[name] = value
    return value
