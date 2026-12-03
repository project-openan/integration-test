"""Minimal AgentCard fixtures accepted by the SDK transport.

The dict shape is the protobuf JSON form (camelCase) the transport normalizes and
parses with a2a-sdk; ``A2ATransport(agent_cards=[...])`` accepts it directly. No
card here needs a reachable URL: batch A cases never dispatch through the
transport (stub engine clients) or run SelfLoop-only workflows.
"""

from __future__ import annotations


def make_card(name: str, url: str, *, skill_id: str = "e2e-skill") -> dict:
    return {
        "name": name,
        "version": "1.0.0",
        "capabilities": {"streaming": False},
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "provider": {"organization": "OpenAN-E2E", "url": "https://example.invalid"},
        "skills": [],
        "supportedInterfaces": [
            {
                "url": url,
                "protocolBinding": "HTTP+JSON",
                "protocolVersion": "1.0",
            }
        ],
    }


def card_sets() -> dict[str, list[dict]]:
    """Card sets A/B of state-sync-005 plus the invalid set C (two separate updates)."""
    set_a = [
        make_card("alpha", "http://127.0.0.1:9101/a", skill_id="alpha-skill"),
        make_card("beta", "http://127.0.0.1:9102/a", skill_id="beta-skill"),
    ]
    set_b = [
        make_card("alpha", "http://127.0.0.1:9103/b", skill_id="alpha-skill"),
        make_card("gamma", "http://127.0.0.1:9104/b", skill_id="gamma-skill"),
    ]
    return {"A": set_a, "B": set_b}


def duplicate_cards() -> list[dict]:
    """Card set C, first half: the same name twice."""
    card = make_card("alpha", "http://127.0.0.1:9105/c")
    return [card, dict(card)]


def card_without_interfaces() -> list[dict]:
    """Card set C, second half: a card missing supported_interfaces."""
    return [
        {k: v for k, v in make_card("delta", "http://127.0.0.1:9106/c").items()
         if k != "supportedInterfaces"}
    ]
