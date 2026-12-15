"""Provider-reported cumulative counters for one model request."""
from dataclasses import dataclass


@dataclass
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    def observe(self, reported, *, chat=False) -> None:
        if reported is None:
            return
        fields = ("prompt_tokens", "completion_tokens") if chat else ("input_tokens", "output_tokens")
        for name, source in zip(("input_tokens", "output_tokens", "total_tokens"), (*fields, "total_tokens")):
            value = getattr(reported, source, None)
            if type(value) is int and 0 <= value <= 2 ** 63 - 1:
                setattr(self, name, value)

    def known(self) -> dict[str, int]:
        return {key: value for key, value in vars(self).items() if value is not None}
