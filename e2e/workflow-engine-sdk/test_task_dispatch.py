"""Source CSV: docs/plans/26-winter/testcases-workflow-engine-sdk.csv

Covered case IDs:
FIT-workflow-engine-sdk-task-dispatch-001..006,008

Every case in this module interacts with the mockagent reference stack (and,
for 004, with the deployed registry-center), so each case skips with a clear
reason when the gateway or the cluster variables are not available.
"""
from __future__ import annotations

import asyncio
import json
import os

import httpx
import pytest
from workflow_engine.client.a2a_transport import A2ATransport
from workflow_engine.client.engine_client import WorkflowEngineClient
from workflow_engine.core.executor import WorkflowExecutor
from workflow_engine.core.models import Workflow
from workflow_engine.registry.registry_client import RegistryClient
from workflow_engine.runner import execute_psop

from utils.barrier import RendezvousProxy
from utils.callbacks import (
    TASK_T_URI,
    EventCollector,
    RecordingControlPoint,
    TaskTControlPoint,
)
from utils.env import WsdkEnv
from utils.mockagent import (
    ASSURANCE_AGENT,
    RAN_AGENT,
    RAN_SKILL,
    card_for,
    require_gateway,
    require_seed_cards,
)
from utils.psop import (
    diagnose_report,
    diagnose_two_skills,
    ran_only,
    two_agent_single_step,
    write_psop,
)
from utils.teardown import close_sync, delete_path

pytestmark = [
    getattr(pytest.mark, "workflow-engine-sdk"),
    getattr(pytest.mark, "26-winter"),
]


def _assert_no_llm_env() -> None:
    assert not any(key.startswith("A2AT_LLM_") for key in os.environ), (
        "A2AT_LLM_* must stay unset so the Task-T payload is deterministic"
    )


def _capture_into(store):
    def on_finish(result, events) -> None:
        store.append((result, list(events)))
    return on_finish


def _record_into(collector):
    def record(event) -> dict:
        collector.on_event(event["type"], event["data"])
        return event
    return record


@getattr(pytest.mark, "FIT-workflow-engine-sdk-task-dispatch-001")
@getattr(pytest.mark, "P0")
@getattr(pytest.mark, "smoke")
async def test_task_t_request_reaches_agentcard_agent(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-task-dispatch-001: Dispatch a Task-T request to an AgentCard agent"""
    _assert_no_llm_env()
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("task-dispatch-001", ran_only(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)

    transport = A2ATransport(agent_cards=seed, send_timeout_seconds=120)
    client = WorkflowEngineClient(transport)
    collector = EventCollector()
    control = TaskTControlPoint()
    captured: list = []

    async for event in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=[],
        control_point=control,
        engine_client=client,
        on_finish=_capture_into(captured),
        on_event=_record_into(collector),
    ):
        pass

    assert transport.agent_names == [card["name"] for card in seed]
    card = transport.get_card(RAN_AGENT)
    assert card is not None and list(card.supported_interfaces)

    assert len(captured) == 1
    result, _events = captured[0]
    assert result.success is True
    entry = result.history[0]
    assert entry["agent"] == RAN_AGENT
    assert entry["status"] == "success"
    assert entry["outputs"]
    assert control.task_requests[0].skill == RAN_SKILL

    agent_requests = collector.by_type("agent_request")
    assert len(agent_requests) == 1
    request_data = agent_requests[0]
    assert request_data["agent"] == RAN_AGENT
    assert TASK_T_URI in request_data["content"]["extensions"]
    assert request_data["content"]["metadata"][TASK_T_URI]

    assert entry["error"] == "" and entry["error_code"] == ""

    await client.close()
    fixture.unlink()
    collector.clear()
    captured.clear()
    assert os.path.exists(fixture) is False
    assert collector.events == [] and captured == []


@getattr(pytest.mark, "FIT-workflow-engine-sdk-task-dispatch-002")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_each_subtask_routes_to_its_agent_and_skill(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-task-dispatch-002: Route each subtask to the PSOP agent and skill"""
    _assert_no_llm_env()
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("task-dispatch-002", diagnose_two_skills(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)

    transport = A2ATransport(agent_cards=seed, send_timeout_seconds=120)
    client = WorkflowEngineClient(transport)
    collector = EventCollector()
    control = TaskTControlPoint()
    captured: list = []

    async for event in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=[],
        control_point=control,
        engine_client=client,
        on_finish=_capture_into(captured),
        on_event=_record_into(collector),
    ):
        pass

    assert len(captured) == 1
    result, _ = captured[0]
    assert result.success is True
    diagnose_calls = [
        request for request in control.task_requests if request.step_name == "diagnose"
    ]
    assert len(diagnose_calls) == 2

    pairs = {(request.agent_name, request.skill) for request in diagnose_calls}
    assert pairs == {
        (RAN_AGENT, RAN_SKILL),
        (ASSURANCE_AGENT, "Service Assurance Root Cause Analysis"),
    }
    assert all(request.instruction == "shared diagnosis" for request in diagnose_calls)
    assert all(request.input.text == "shared diagnosis" for request in diagnose_calls)

    agent_requests = collector.by_type("agent_request")
    assert {data["agent"] for data in agent_requests} == {RAN_AGENT, ASSURANCE_AGENT}
    assert transport.get_card(RAN_AGENT).supported_interfaces[0].url == (
        f"{wsdk_env.gateway_url}/agents/an-l4-ran-agent")
    assert transport.get_card(ASSURANCE_AGENT).supported_interfaces[0].url == (
        f"{wsdk_env.gateway_url}/agents/an-l4-service-assurance-agent")

    assert set(result.step_outputs["diagnose"].keys()) == {
        f"shared diagnosis [{RAN_AGENT}#0]",
        f"shared diagnosis [{ASSURANCE_AGENT}#1]",
    }

    await client.close()
    fixture.unlink()
    collector.clear()
    captured.clear()
    assert os.path.exists(fixture) is False


@getattr(pytest.mark, "FIT-workflow-engine-sdk-task-dispatch-003")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
async def test_same_step_subtasks_dispatch_concurrently(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-task-dispatch-003: Dispatch same-step subtasks concurrently"""
    _assert_no_llm_env()
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    fixture = write_psop("task-dispatch-003", two_agent_single_step(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)

    proxy = RendezvousProxy(wsdk_env.gateway_url, group_size=2, timeout=5.0)
    await proxy.start()
    cleanup.add("abort rendezvous proxy", proxy.abort)
    barrier_cards = []
    for card in seed:
        if card.get("name") in (RAN_AGENT, ASSURANCE_AGENT):
            held = json.loads(json.dumps(card))
            agent_id = held["name"].removeprefix("mockagent_")
            interface = dict(held["supportedInterfaces"][0])
            interface["url"] = f"{proxy.base_url}/agents/{agent_id}"
            held["supportedInterfaces"] = [interface]
            barrier_cards.append(held)
    assert len(barrier_cards) == 2

    control = TaskTControlPoint()
    captured: list = []
    async for _ in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=barrier_cards,
        control_point=control,
        send_timeout_seconds=10,
        on_finish=_capture_into(captured),
    ):
        pass

    assert len(captured) == 1
    result, _ = captured[0]
    assert result.success is True and result.error is None

    assert proxy.release_log and proxy.release_log[0] == 2
    assert len(proxy.arrivals) == 2

    assert len(result.history) == 2
    assert {entry["agent"] for entry in result.history} == {RAN_AGENT, ASSURANCE_AGENT}
    assert len(result.step_outputs["collect"]) == 2

    await proxy.stop()
    fixture.unlink()
    assert os.path.exists(fixture) is False


@getattr(pytest.mark, "FIT-workflow-engine-sdk-task-dispatch-004")
@getattr(pytest.mark, "P1")
@getattr(pytest.mark, "full")
@getattr(pytest.mark, "with-workload-cluster")
async def test_agent_cards_loaded_from_registry_center(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-task-dispatch-004: Load AgentCards from registry-center then dispatch"""
    _assert_no_llm_env()
    if not wsdk_env.registry_url or not wsdk_env.registry_token:
        pytest.skip("REGISTRY_CENTER_URL / REGISTRY_ACCESS_TOKEN are not set")
    try:
        async with httpx.AsyncClient(timeout=5.0, verify=False) as probe:
            await probe.get(wsdk_env.registry_url)
    except httpx.HTTPError:
        pytest.skip(f"registry-center is not reachable at {wsdk_env.registry_url}")
    require_gateway(wsdk_env)
    require_seed_cards(wsdk_env)
    fixture = write_psop("task-dispatch-004", ran_only(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)

    registry = RegistryClient(
        url=wsdk_env.registry_url,
        access_token=wsdk_env.registry_token,
        ssl_verify=False,
        ca_certs_path=wsdk_env.registry_ca or None,
    )
    cards_before = await registry.fetch_agent_cards()
    stub_cards = [card for card in cards_before
                  if card.provider.organization == "OpenAN-Stub"]
    assert len(stub_cards) >= 21, (
        f"expected >=21 OpenAN-Stub cards, saw {len(stub_cards)} of {len(cards_before)}")
    assert all(
        card.name and card.capabilities and list(card.supported_interfaces)
        for card in stub_cards
    )

    card = await registry.fetch_agent_card(RAN_AGENT, "OpenAN-Stub")
    assert card is not None and card.name == RAN_AGENT
    assert card.provider.organization == "OpenAN-Stub"
    without_org = await registry.fetch_agent_card(RAN_AGENT)
    assert without_org is not None and without_org.name == RAN_AGENT
    ambiguous = [item for item in cards_before if item.name == RAN_AGENT]
    if len(ambiguous) > 1:
        with pytest.raises(ValueError, match="Multiple AgentCards matched"):
            await registry.fetch_agent_card(RAN_AGENT)

    control = TaskTControlPoint()
    captured: list = []
    async for _ in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=[card],
        control_point=control,
        send_timeout_seconds=120,
        on_finish=_capture_into(captured),
    ):
        pass

    assert captured[0][0].success is True
    entry = captured[0][0].history[0]
    assert entry["agent"] == RAN_AGENT and entry["status"] == "success"
    assert entry["task_id"] and any(
        interface.url and interface.url.startswith(f"{wsdk_env.gateway_url}/agents/")
        for interface in card.supported_interfaces
    )

    cards_after = await registry.fetch_agent_cards()
    assert len(cards_after) == len(cards_before)

    fixture.unlink()
    captured.clear()
    assert os.path.exists(fixture) is False


@getattr(pytest.mark, "FIT-workflow-engine-sdk-task-dispatch-005")
@getattr(pytest.mark, "P2")
@getattr(pytest.mark, "full")
async def test_dispatch_fails_when_target_agent_is_absent(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-task-dispatch-005: Fail dispatch when the target AgentCard is absent"""
    _assert_no_llm_env()
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    psop = diagnose_report()
    psop["steps"][0]["subtasks"][0]["agent"] = "mockagent_not_registered"
    fixture = write_psop("task-dispatch-005", psop, wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)

    transport = A2ATransport(agent_cards=seed, send_timeout_seconds=120)
    client = WorkflowEngineClient(transport)
    collector = EventCollector()
    control = TaskTControlPoint()
    captured: list = []

    async for event in execute_psop(
        psop=json.loads(fixture.read_text(encoding="utf-8")),
        agent_cards=[],
        control_point=control,
        engine_client=client,
        on_finish=_capture_into(captured),
        on_event=_record_into(collector),
    ):
        pass

    assert len(captured) == 1
    result, _ = captured[0]
    assert result.success is False

    diagnose = next(entry for entry in result.history if entry["step"] == "diagnose")
    assert diagnose["status"] == "failed"
    assert diagnose["error_code"] == "workflow.execution_failed"
    assert diagnose["error"] == "Agent not found: mockagent_not_registered"

    assert collector.by_type("agent_request") == []
    assert "report" not in result.step_outputs
    assert control.self_calls == []

    await client.close()
    fixture.unlink()
    collector.clear()
    captured.clear()
    assert os.path.exists(fixture) is False


@getattr(pytest.mark, "FIT-workflow-engine-sdk-task-dispatch-006")
@getattr(pytest.mark, "P0")
@getattr(pytest.mark, "smoke")
async def test_remote_timeout_and_unreachable_fail_stably(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-task-dispatch-006: Fail dispatch when the remote agent times out or is unreachable"""
    _assert_no_llm_env()
    require_gateway(wsdk_env)
    fixture = write_psop("task-dispatch-006", diagnose_report(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    psop = json.loads(fixture.read_text(encoding="utf-8"))

    async def _black_hole(reader, writer):
        try:
            await asyncio.wait_for(asyncio.Event().wait(), timeout=15.0)
        except TimeoutError:
            pass

    black_hole = await asyncio.start_server(_black_hole, "127.0.0.1", 0)

    def _close_black_hole() -> None:
        try:
            black_hole.close()
        except Exception:
            pass

    cleanup.add("close black-hole listener", _close_black_hole)
    black_hole_port = black_hole.sockets[0].getsockname()[1]

    timeout_card = {
        "name": "fit_timeout_agent",
        "description": "accepts and never answers",
        "version": "1.0.0",
        "capabilities": {"streaming": False},
        "supportedInterfaces": [{
            "url": f"http://127.0.0.1:{black_hole_port}",
            "protocolBinding": "HTTP+JSON", "protocolVersion": "1.1",
        }],
    }
    unreachable_card = {
        "name": "fit_unreachable_agent",
        "description": "connection refused",
        "version": "1.0.0",
        "capabilities": {"streaming": False},
        "supportedInterfaces": [{
            "url": "http://127.0.0.1:1",
            "protocolBinding": "HTTP+JSON", "protocolVersion": "1.1",
        }],
    }

    for variant, card, expected_code, expected_error in (
        ("timeout", timeout_card, "workflow.cancelled", None),
        ("unreachable", unreachable_card, "workflow.execution_failed", "All connection attempts failed"),
    ):
        variant_psop = json.loads(json.dumps(psop))
        variant_psop["steps"][0]["subtasks"][0]["agent"] = card["name"]
        transport = A2ATransport(
            agent_cards=[card],
            send_timeout_seconds=3,
            httpx_client=httpx.AsyncClient(trust_env=False),
        )
        for attempt in (1, 2):
            control = RecordingControlPoint()
            client = WorkflowEngineClient(transport)
            executor = WorkflowExecutor(
                Workflow.from_dict(variant_psop), control, client,
            )
            result = await asyncio.wait_for(executor.run(), timeout=10.0)
            diagnose = next(entry for entry in result.history if entry["step"] == "diagnose")
            assert diagnose["status"] == "failed", f"{variant} attempt {attempt}"
            assert diagnose["error"], f"{variant} attempt {attempt}"
            assert diagnose["error_code"] == expected_code, (
                f"{variant} attempt {attempt}: {diagnose}"
            )
            if expected_error:
                assert diagnose["error"] == expected_error
            assert "report" not in result.step_outputs
            assert control.self_calls == []
            close_sync(client)
        close_sync(transport)

    _close_black_hole()
    fixture.unlink()
    assert os.path.exists(fixture) is False


@getattr(pytest.mark, "FIT-workflow-engine-sdk-task-dispatch-008")
@getattr(pytest.mark, "P0")
@getattr(pytest.mark, "smoke")
async def test_dispatch_rejects_missing_or_undeclared_task_t_extension(wsdk_env: WsdkEnv, cleanup):
    """FIT-workflow-engine-sdk-task-dispatch-008: Reject a dispatch whose required A2A-T extension is missing or undeclared"""
    _assert_no_llm_env()
    require_gateway(wsdk_env)
    seed = require_seed_cards(wsdk_env)
    ran_seed = card_for(seed, RAN_AGENT)

    required_card = json.loads(json.dumps(ran_seed))
    for extension in required_card["capabilities"]["extensions"]:
        if extension["uri"] == TASK_T_URI:
            extension["required"] = True
    plain_card = json.loads(json.dumps(ran_seed))
    plain_card["name"] = "mockagent_an-l4-ran-agent-plain"
    plain_card["capabilities"]["extensions"] = []
    plain_card["supportedInterfaces"] = [dict(plain_card["supportedInterfaces"][0])]
    plain_card["supportedInterfaces"][0]["url"] = (
        f"{wsdk_env.gateway_url}/agents/an-l4-ran-agent-plain")

    fixture = write_psop("task-dispatch-008", diagnose_report(), wsdk_env.fixture_dir)
    cleanup.add("delete fixture", delete_path, fixture)
    plain_psop = diagnose_report()
    plain_psop["steps"][0]["subtasks"][0]["agent"] = plain_card["name"]

    transport = A2ATransport(
        agent_cards=[required_card, plain_card], send_timeout_seconds=120)
    client = WorkflowEngineClient(transport)

    variants = [
        (
            "missing-required", json.loads(json.dumps(diagnose_report())),
            TaskTControlPoint(activate_task_t=False),
            "Required extension not activated: " + TASK_T_URI,
        ),
        (
            "undeclared-activation", plain_psop,
            TaskTControlPoint(activate_task_t=True),
            "Extension not declared by AgentCard: " + TASK_T_URI,
        ),
    ]
    for label, psop, control, expected_error in variants:
        collector = EventCollector()
        captured: list = []
        async for event in execute_psop(
            psop=psop, agent_cards=[], control_point=control, engine_client=client,
            on_finish=_capture_into(captured),
            on_event=_record_into(collector),
        ):
            pass
        assert len(captured) == 1, label
        result, _ = captured[0]
        assert result.success is False, label
        diagnose = next(entry for entry in result.history if entry["step"] == "diagnose")
        assert diagnose["status"] == "failed", label
        assert diagnose["error_code"] == "workflow.execution_failed", label
        assert diagnose["error"] == expected_error, label
        assert collector.by_type("agent_response") == [], label
        assert len(collector.by_type("agent_request")) == 1, label
        assert set(result.step_outputs) == {"diagnose"}, label
        assert control.self_calls == [], label
        collector.clear()
        captured.clear()

    await client.close()
    fixture.unlink()
    assert os.path.exists(fixture) is False
