"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

mockagent reference-stack helpers: AgentCard seed loading and gateway
readiness probing. The compose stack behind MOCKAGENT_GATEWAY_URL is
provisioned by the environment provider; a case that cannot reach it skips
with a clear reason instead of failing.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from utils.env import WsdkEnv
from utils.psop import ASSURANCE_AGENT, ASSURANCE_SKILL, RAN_AGENT, RAN_SKILL

__all__ = [
    "ASSURANCE_AGENT", "ASSURANCE_SKILL", "RAN_AGENT", "RAN_SKILL",
    "card_for", "gateway_reachable", "load_seed_cards", "require_gateway",
    "require_seed_cards", "seed_cards_path",
]

GATEWAY_TIMEOUT_SECONDS = 3.0


def seed_cards_path(env: WsdkEnv) -> Path:
    return env.compose_dir / "registry_seed" / "agentcard.json"


def load_seed_cards(env: WsdkEnv) -> list[dict]:
    raw = json.loads(seed_cards_path(env).read_text(encoding="utf-8"))
    cards = raw if isinstance(raw, list) else raw.get("agentCards", [])
    assert cards, f"no AgentCards in {seed_cards_path(env)}"
    return cards


def gateway_reachable(env: WsdkEnv) -> bool:
    try:
        response = httpx.get(env.gateway_url, timeout=GATEWAY_TIMEOUT_SECONDS)
    except httpx.HTTPError:
        return False
    return response.status_code < 600


def require_gateway(env: WsdkEnv) -> None:
    if not gateway_reachable(env):
        pytest.skip(
            f"mockagent gateway is not reachable at {env.gateway_url}; "
            "set MOCKAGENT_GATEWAY_URL or start the compose stack"
        )


def require_seed_cards(env: WsdkEnv) -> list[dict]:
    if not seed_cards_path(env).is_file():
        pytest.skip(f"AgentCard seed file is missing: {seed_cards_path(env)}")
    return load_seed_cards(env)


def card_for(cards: list[dict], name: str) -> dict:
    for card in cards:
        if card.get("name") == name:
            return card
    raise AssertionError(f"seed has no AgentCard named {name}")
