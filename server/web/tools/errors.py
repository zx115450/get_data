"""Shared Tool Runtime errors (avoid circular imports between handlers and runtime)."""


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
