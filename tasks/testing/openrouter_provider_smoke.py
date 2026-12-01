"""Make one bounded, real GPT-5.5/OpenAI-Flex connectivity request."""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services/ai"))
sys.path.insert(0, str(ROOT / "services"))

from rag.generation.openai_compatible import OpenAICompatibleGenerator

from app.runtime.openrouter_budget import OpenRouterBudget

MODEL = "openai/gpt-5.5"
PROVIDER = "openai/flex"
PROMPT_PRICE = Decimal("2.50")
COMPLETION_PRICE = Decimal("15.00")
BUDGET = Decimal("2.50")
MAX_PROMPT_TOKENS = 1024
MAX_COMPLETION_TOKENS = 64


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-auto-topup-disabled",
        action="store_true",
        help="confirm in the OpenRouter account UI that auto-recharge is disabled",
    )
    args = parser.parse_args()
    if not args.confirm_auto_topup_disabled:
        print(
            '{"status":"BLOCKED","reason":"verify disabled auto-topup before paid inference"}'
        )
        return 2

    secret_path = ROOT / ".testing/openrouter.key"
    budget_path = ROOT / ".testing/openrouter-budget/budget.sqlite3"
    try:
        api_key = secret_path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        print('{"status":"BLOCKED","reason":"OpenRouter secret file unavailable"}')
        return 2
    if not api_key.startswith("sk-or-v1-"):
        print('{"status":"BLOCKED","reason":"OpenRouter credential format rejected"}')
        return 2

    budget = OpenRouterBudget(
        budget_path,
        budget_usd=BUDGET,
        prompt_price_per_million=PROMPT_PRICE,
        completion_price_per_million=COMPLETION_PRICE,
        max_requests_per_minute=1,
    )
    generator = OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        api_key,
        model=MODEL,
        context_tokens=MAX_PROMPT_TOKENS,
        max_new_tokens=MAX_COMPLETION_TOKENS,
        output_ceiling=128,
        timeout=30,
        openrouter_provider=PROVIDER,
        openrouter_max_price={
            "prompt": float(PROMPT_PRICE),
            "completion": float(COMPLETION_PRICE),
        },
        budget_guard=budget,
    )
    try:
        result = generator.generate(
            [{
                "role": "user",
                "content": 'Return exactly the JSON object {"ok":true}.',
            }],
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["ok"],
                "properties": {"ok": {"type": "boolean"}},
            },
            max_new_tokens=MAX_COMPLETION_TOKENS,
        )
        answer = json.loads(result["text"])
        if answer != {"ok": True}:
            raise ValueError("structured provider smoke returned an invalid result")
        usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
        report = {
            "status": "PASS",
            "model": MODEL,
            "provider": result.get("provider") or PROVIDER,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            "cost_usd": result.get("cost_usd"),
            "budget": budget.snapshot(),
        }
        print(json.dumps(report, sort_keys=True))
        return 0
    except (OSError, TimeoutError, ValueError):
        snapshot = budget.snapshot()
        print(json.dumps({"status": "FAIL", "model": MODEL, "budget": snapshot}, sort_keys=True))
        return 1
    finally:
        generator.close()


if __name__ == "__main__":
    sys.exit(main())
