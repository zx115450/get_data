"""Repair common LLM / hand-written testlib mistakes before compile+run."""
from __future__ import annotations

import re

_MAIN = re.compile(r"int\s+main\s*\([^)]*\)\s*\{")
_MAIN_EMPTY = re.compile(r"int\s+main\s*\(\s*(?:void)?\s*\)")
_TESTLIB = re.compile(r'#\s*include\s*[<"]testlib\.h[>"]')
_TOKEN_CALL = re.compile(r"\binf\.(?:readToken|readWord)\(\s*\)")
_LAYOUT_CALL = re.compile(r"\binf\.(?:readEoln|readSpace)\s*\([^)]*\)\s*;")
_STRICT_TRUE = re.compile(r"inf\.strict\s*=\s*true\s*;")
_SEPARATOR_HELPER = """
static void __gd_skipBlanks() {
    while (true) {
        int c = inf.curChar();
        if (c != ' ' && c != '\\n' && c != '\\r' && c != '\\t') break;
        inf.readChar();
    }
}
static std::string __gd_nextToken() {
    __gd_skipBlanks();
    return inf.readToken();
}
static void __gd_readEof() {
    __gd_skipBlanks();
    inf.readEof();
}
"""


def _hoist_testlib(source: str) -> str:
    """testlib must be included before other headers so it overrides random()."""
    match = _TESTLIB.search(source)
    if not match:
        return source
    line_start = source.rfind("\n", 0, match.start()) + 1
    line_end = source.find("\n", match.end())
    line_end = len(source) if line_end < 0 else line_end + 1
    if not source[:line_start].lstrip().startswith("#"):
        return source
    line = source[line_start:line_end]
    if not line.lstrip().startswith("#include"):
        return source
    return line + source[:line_start] + source[line_end:]


def ensure_testlib_registration(source: str, role: str) -> str:
    """Ensure C++ sources that include testlib.h call the matching register* API.

    Auto-filled generators often use rnd / inf without registerGen / registerValidation,
    which exits with: Call register-function in the first line of the main …
    """
    if not source or not _TESTLIB.search(source):
        return source
    source = _hoist_testlib(source)
    if role == "checker":
        return source
    if role == "generator":
        if "registerGen" in source:
            return source
        call = "registerGen(argc, argv, 1);"
    elif role == "validator":
        if "registerValidation" in source:
            return source
        call = "registerValidation(argc, argv);"
    else:
        return source

    text = source
    if _MAIN_EMPTY.search(text) and not re.search(r"int\s+main\s*\(\s*int\b", text):
        text = _MAIN_EMPTY.sub("int main(int argc, char* argv[])", text, count=1)
    match = _MAIN.search(text)
    if not match:
        return source
    return text[: match.end()] + f"\n    {call}\n" + text[match.end() :]


def ensure_validator_token_separators(source: str) -> str:
    """Drop layout checks and skip any run of spaces or newlines between tokens.

    readEoln / readSpace, and a single expected blank before readToken, reject
    legal inputs over spacing that does not affect the data.
    """
    if not source or not _TESTLIB.search(source):
        return source
    text = _LAYOUT_CALL.sub("", source)
    text = _STRICT_TRUE.sub("inf.strict = false;", text)
    if "registerValidation" in text and "inf.strict" not in text:
        text = text.replace(
            "registerValidation(argc, argv);",
            "registerValidation(argc, argv);\n    inf.strict = false;",
            1,
        )
    if "__gd_nextToken" in text or not _TOKEN_CALL.search(text):
        return text
    text = _TOKEN_CALL.sub("__gd_nextToken()", text)
    text = text.replace("inf.readEof()", "__gd_readEof()")
    include = _TESTLIB.search(text)
    if not include:
        return text
    end = text.find("\n", include.end())
    if end < 0:
        end = include.end()
    return text[: end + 1] + _SEPARATOR_HELPER + text[end + 1 :]
