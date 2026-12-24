---

### `ARCHITECTURE.md`

```markdown
# Twiggy Genie Architecture

## System Overview

Twiggy Genie separates **untrusted/raw catalog data**, **LLM tool orchestration**, and **deterministic checkout guardrails**:

```text
React UI / Eval Harness
        │
        ▼
TwiggyAgent (google-genai, AFC disabled, retry/backoff)
        │  httpx (compact summaries, no raw prompt injection pass-through)
        ▼
FastAPI Backend (deterministic diet/allergen/open/confirmation/₹2k gates)
        │
        ▼
Catalog & Session State (restaurants, dishes, carts, orders)