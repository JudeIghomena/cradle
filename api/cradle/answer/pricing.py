"""Cost of a Claude call from its usage, in US dollars (prices per million tokens, checked 2026-12-12).

A refusal fallback may answer on another model, so the price follows the model that actually served the
response. An unknown model is priced as the configured answer model and logged, never silently free.
"""

from dataclasses import dataclass

from cradle.core.logging import log


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_write: float
    cache_read: float


PRICES = {
    "claude-opus-5-5": Price(4.00, 20.00, 5.00, 0.20),
    "claude-sonnet-5-5": Price(2.00, 10.00, 2.50, 0.10),
    # Possible fallback models
    "claude-opus-5": Price(5.00, 25.00, 6.25, 0.50),
    "claude-opus-4-8": Price(5.00, 25.00, 6.25, 0.50),
    "claude-sonnet-5": Price(2.00, 10.00, 2.50, 0.20),
}


# The Claude web search tool, per search (External check), on top of the tokens.
WEB_SEARCH_USD = 0.01


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    def cost_usd(self, default_model: str) -> float:
        price = PRICES.get(self.model)
        if price is None:
            log.warning("pricing.unknown_model", model=self.model)
            price = PRICES[default_model]
        total = (
            self.input_tokens * price.input
            + self.output_tokens * price.output
            + self.cache_write_tokens * price.cache_write
            + self.cache_read_tokens * price.cache_read
        ) / 1_000_000
        return round(total, 6)
