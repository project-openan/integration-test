from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

E2E_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = E2E_ROOT / ".env"
OPENAN_ROOT = E2E_ROOT.parents[1]


def load_dotenv_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _value(name: str, dotenv: dict[str, str], default: str = "") -> str:
    return os.environ.get(name) or dotenv.get(name) or default


@dataclass(frozen=True)
class WsdkEnv:
    gateway_url: str
    compose_dir: Path
    sdk_source: Path
    fixture_dir: Path
    registry_url: str
    registry_token: str
    registry_ca: str
    orchestration_url: str
    center_events_url: str
    execution_token: str
    execution_source: str
    execution_spool: str
    orchestration_psop_id: str
    orchestration_host_agent: str
    orch_api_token: str
    center_storage_dir: str

    @classmethod
    def load(cls) -> WsdkEnv:
        dotenv = load_dotenv_file(ENV_FILE)
        fixture_dir = _value("SDK_FIXTURE_DIR", dotenv) or str(
            Path(tempfile.gettempdir()) / "workflow-engine-sdk-e2e")
        return cls(
            gateway_url=_value("MOCKAGENT_GATEWAY_URL", dotenv) or "http://127.0.0.1:9300",
            compose_dir=Path(_value("MOCKAGENT_COMPOSE_DIR", dotenv) or (OPENAN_ROOT / "openan-demo" / "mockagent")),
            sdk_source=Path(_value("WORKFLOW_ENGINE_SDK_SOURCE", dotenv) or (OPENAN_ROOT / "workflow-engine-sdk-python")),
            fixture_dir=Path(fixture_dir),
            registry_url=_value("REGISTRY_CENTER_URL", dotenv),
            registry_token=_value("REGISTRY_ACCESS_TOKEN", dotenv),
            registry_ca=_value("REGISTRY_CA_CERT", dotenv),
            orchestration_url=_value("ORCHESTRATION_CENTER_URL", dotenv) or "http://127.0.0.1:5001",
            center_events_url=_value("OPENAN_CENTER_EVENTS_URL", dotenv),
            execution_token=_value("OPENAN_EXECUTION_TOKEN", dotenv),
            execution_source=_value("OPENAN_EXECUTION_SOURCE", dotenv),
            execution_spool=_value("OPENAN_EXECUTION_SPOOL", dotenv),
            orchestration_psop_id=_value("ORCHESTRATION_PSOP_ID", dotenv),
            orchestration_host_agent=_value("ORCHESTRATION_HOST_AGENT", dotenv),
            orch_api_token=_value("ORCH_API_TOKEN", dotenv),
            center_storage_dir=_value("ORCH_WORKFLOW_STORAGE_DIR", dotenv),
        )
