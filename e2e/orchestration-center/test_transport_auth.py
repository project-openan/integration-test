# Copyright (c) 2026 Huawei Technologies Co, Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""The 26-winter transport-auth FIT case for orchestration-center.

The function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv, run on disposable
spawned instances (``utils.center``) with the disposable TLS material from
``drivers/gen_certs.py`` (via the ``tls_certs`` fixture):

- TLS-HTTP / TLS-HTTPS: account mode over HTTP loopback and over HTTPS
  without required client certificates — the credentialed workflow read
  works on both transports and the uncredentialed read is denied;
- TLS-MTLS (``external.auth.mode=mtls``, ``verify_client`` on): the public
  PSOP read succeeds with the certificate the configured CA signed, and no
  protected response is ever served to clients without a valid certificate
  (the TLS handshake itself refuses missing and out-of-CA certificates);
- TLS-PROXY: account mode behind the trusted TLS-terminating proxy
  (``drivers/tls_proxy.py``) — the browser session cookie is issued with
  ``Secure`` and ``HttpOnly``, browser-style reads work from the configured
  origin, HTTPS-terminated report ingestion is accepted, and a direct plain
  HTTP ingest from the non-loopback (untrusted) source is refused with
  ``HTTPS_REQUIRED`` problem+json.

Deterministic assertions only; the final step of every leg is cleanup (the
disposable instances, proxy and certificate material leave nothing behind).
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from utils import spawned
from utils.drivers import TlsProxyDriver, free_port
from utils.http import HttpError, request
from utils.observation import complete_run_batch, post_batch, problem_code
from utils.psops import one_step_psop, unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
]

INTERNAL = "/rest/v1/orchestrate"
BROWSER_ORIGIN = "http://127.0.0.1:3003"  # the workflow designer's default origin


def _note(message: str):
    import logging
    logging.getLogger("openan-e2e-oc").info("%s", message)


def _stop_instance_best_effort(instance):
    problems = instance.stop()
    if problems:
        raise RuntimeError(f"instance stop problems: {problems}")


def _shut_down_proxy_best_effort(proxy):
    problems = proxy.shutdown()
    if problems:
        raise RuntimeError(f"proxy shutdown problems: {problems}")


def _publish(client, psop_id: str, label: str):
    res = client.create_workflow(one_step_psop(psop_id))
    assert res.status == 201, f"{label}: publish: HTTP {res.status}: {res.body[:300]}"


def _account_transport_legs(instance, client, psop_id: str, label: str):
    """The account-Bearer read works; the uncredentialed read is denied."""
    res = client.get_workflow(psop_id)
    assert res.status == 200, \
        f"{label}: the account Bearer read failed: HTTP {res.status}: {res.body[:200]}"
    res = request("GET", instance.base_url + f"{INTERNAL}/workflows/{psop_id}")
    assert res.status == 401, \
        f"{label}: the uncredentialed internal read must be denied, got HTTP {res.status}"
    res = request("GET", instance.base_url + f"/api/v1/orchestrate/psop/{psop_id}")
    assert res.status == 401, \
        f"{label}: the uncredentialed public read must be denied, got HTTP {res.status}"


@getattr(pytest.mark, "FIT-orchestration-center-feature-configuration-006")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_feature_configuration_006_account_and_certificate_auth_over_tls(
        center_runtime, oc_env, tls_certs, cleanup, tmp_path):
    """FIT-orchestration-center-feature-configuration-006: account and certificate auth over every TLS transport profile."""
    run_id = unique_workflow_id("fc6")

    # ---- Profile 1: TLS-HTTP (user mode over the HTTP loopback) -----------
    http_instance = spawned.start_instance(center_runtime, oc_env, "fc6-tls-http",
                                           backend="file")
    cleanup.add("stop tls-http instance", _stop_instance_best_effort, http_instance)
    http_client, _ = spawned.login_admin(http_instance, center_runtime.admin_password,
                                         label="fc6-tls-http")
    http_psop = f"e2e-fc6-http-{run_id}"
    _publish(http_client, http_psop, "fc6-tls-http")
    _account_transport_legs(http_instance, http_client, http_psop, "fc6-tls-http")
    assert http_client.delete_workflow(http_psop).status == 200, \
        "fc6-tls-http: the fixture workflow is still readable after the delete"
    problems = http_instance.stop()
    assert not problems, "fc6-tls-http: instance stop problems"

    # ---- Profile 2: TLS-HTTPS (HTTPS without required client certs) -------
    https_instance = spawned.start_instance(
        center_runtime, oc_env, "fc6-tls-https", backend="file",
        tls_certs=tls_certs, enable_https=True, verify_client=False,
        health_ca_cert=tls_certs.ca)
    cleanup.add("stop tls-https instance", _stop_instance_best_effort, https_instance)
    # The client verifies the chain against the test CA (no -k shortcut).
    https_client, _ = spawned.login_admin(
        https_instance, center_runtime.admin_password, label="fc6-tls-https",
        verify_tls=True, ca_cert=tls_certs.ca)
    https_psop = f"e2e-fc6-https-{run_id}"
    _publish(https_client, https_psop, "fc6-tls-https")
    _account_transport_legs(https_instance, https_client, https_psop, "fc6-tls-https")
    assert https_client.delete_workflow(https_psop).status == 200, \
        "fc6-tls-https: the fixture workflow is still readable after the delete"
    problems = https_instance.stop()
    assert not problems, "fc6-tls-https: instance stop problems"

    # ---- Profile 3: TLS-MTLS (certificate auth, client verification) -----
    mtls_instance = spawned.start_instance(
        center_runtime, oc_env, "fc6-tls-mtls", backend="file",
        conf_extra={"external.auth.mode": "mtls"},
        tls_certs=tls_certs, enable_https=True, verify_client=True,
        health_ca_cert=tls_certs.ca, health_client_cert=tls_certs.client_cert,
        health_client_key=tls_certs.client_key)
    cleanup.add("stop tls-mtls instance", _stop_instance_best_effort, mtls_instance)
    mtls_client, _ = spawned.login_admin(
        mtls_instance, center_runtime.admin_password, label="fc6-tls-mtls",
        verify_tls=True, ca_cert=tls_certs.ca,
        client_cert=tls_certs.client_cert, client_key=tls_certs.client_key)
    mtls_psop = f"e2e-fc6-mtls-{run_id}"
    _publish(mtls_client, mtls_psop, "fc6-tls-mtls")

    # The certificate the configured CA signed reads the public PSOP.
    res = request("GET", mtls_instance.base_url + f"/api/v1/orchestrate/psop/{mtls_psop}",
                  verify_tls=True, ca_cert=tls_certs.ca,
                  client_cert=tls_certs.client_cert, client_key=tls_certs.client_key)
    assert res.status == 200, \
        f"fc6-tls-mtls: the certificate-authenticated read failed: HTTP {res.status}"
    # external.auth.mode=mtls without an OPENAN_EXECUTION_HOSTS allowlist keeps
    # execution observation in legacy-off mode, so the public read legitimately
    # carries no revision/reporting source (the spec requires only the read).
    assert (res.json or {}).get("data", {}).get("id") == mtls_psop, \
        f"fc6-tls-mtls: the public read returned another workflow: {res.body[:200]}"
    # No protected response reaches clients without a valid certificate: the
    # verified transport itself refuses the missing and out-of-CA material
    # (the request never completes, so the refusal is a transport error).
    with pytest.raises(HttpError):
        request("GET", mtls_instance.base_url + f"/api/v1/orchestrate/psop/{mtls_psop}",
                verify_tls=True, ca_cert=tls_certs.ca)
    with pytest.raises(HttpError):
        request("GET", mtls_instance.base_url + f"/api/v1/orchestrate/psop/{mtls_psop}",
                verify_tls=True, ca_cert=tls_certs.ca,
                client_cert=tls_certs.foreign_client_cert,
                client_key=tls_certs.foreign_client_key)

    assert mtls_client.delete_workflow(mtls_psop).status == 200, \
        "fc6-tls-mtls: the fixture workflow is still readable after the delete"
    problems = mtls_instance.stop()
    assert not problems, "fc6-tls-mtls: instance stop problems"

    # ---- Profile 4: TLS-PROXY (account mode behind the trusted proxy) ----
    proxy_instance = spawned.start_instance(
        center_runtime, oc_env, "fc6-tls-proxy", backend="file", bind_ip="0.0.0.0")
    cleanup.add("stop tls-proxy instance", _stop_instance_best_effort, proxy_instance)
    proxy = TlsProxyDriver(
        oc_env.driver_python,
        port=free_port(),
        upstream=f"127.0.0.1:{proxy_instance.port}",
        cert=tls_certs.server_cert, key=tls_certs.server_key,
        # tls_certs carries the password as a *file path* (the spawned
        # instances read it by that convention); the proxy wants the secret.
        key_password=Path(tls_certs.server_key_password).read_text(
            encoding="utf-8").strip(),
        log_path=tmp_path / "tls-proxy.log")
    proxy.wait_healthy()
    cleanup.add("shut down tls proxy", _shut_down_proxy_best_effort, proxy)

    # The browser session comes through the TLS boundary.
    login_res = request(
        "POST", proxy.base_url + f"{INTERNAL}/auth/login",
        json_body={"username": "admin", "password": center_runtime.admin_password},
        verify_tls=True, ca_cert=tls_certs.ca)
    assert login_res.status == 200, \
        f"fc6-tls-proxy: the browser login failed: HTTP {login_res.status}: {login_res.body[:200]}"
    raw_cookie = next((value for value in login_res.set_cookies
                       if value.startswith("session_token=")), "")
    assert raw_cookie, \
        f"fc6-tls-proxy: the login issued no session cookie: {login_res.set_cookies}"
    assert "httponly" in raw_cookie.lower(), \
        f"fc6-tls-proxy: the session cookie is not HttpOnly: {raw_cookie!r}"
    assert "secure" in raw_cookie.lower(), \
        f"fc6-tls-proxy: the TLS-terminated session cookie is not Secure: {raw_cookie!r}"
    cookie_value = login_res.cookie("session_token")
    cookie_header = f"Cookie: session_token={cookie_value}"
    bearer_header = f"Authorization: Bearer {cookie_value}"

    proxy_psop = f"e2e-fc6-proxy-{run_id}"
    create_res = request("POST", proxy.base_url + f"{INTERNAL}/workflows",
                         json_body={"psop": one_step_psop(proxy_psop)},
                         headers=[cookie_header], verify_tls=True,
                         ca_cert=tls_certs.ca)
    assert create_res.status == 201, \
        f"fc6-tls-proxy: publish: HTTP {create_res.status}: {create_res.body[:300]}"

    # Browser-style reads (cookie + the designer's origin) stay authorized.
    for origin_headers in ([cookie_header],
                           [cookie_header, f"Origin: {BROWSER_ORIGIN}"]):
        res = request("GET", proxy.base_url + f"{INTERNAL}/workflows/{proxy_psop}",
                      headers=origin_headers, verify_tls=True, ca_cert=tls_certs.ca)
        assert res.status == 200, \
            f"fc6-tls-proxy: the browser session read failed: HTTP {res.status}"
    # The public channel rejects the cookie alone and accepts the explicit
    # Bearer carrying the same session value.
    res = request("GET", proxy.base_url + f"/api/v1/orchestrate/psop/{proxy_psop}",
                  headers=[cookie_header], verify_tls=True, ca_cert=tls_certs.ca)
    assert res.status == 401, \
        f"fc6-tls-proxy: the public route accepted cookie-only authentication: HTTP {res.status}"
    res = request("GET", proxy.base_url + f"/api/v1/orchestrate/psop/{proxy_psop}",
                  headers=[bearer_header], verify_tls=True, ca_cert=tls_certs.ca)
    assert res.status == 200, \
        f"fc6-tls-proxy: the explicit Bearer read failed: HTTP {res.status}: {res.body[:200]}"
    revision = ((res.json or {}).get("data") or {}).get("revision")
    reporting_source = ((res.json or {}).get("data") or {}).get("execution_reporting_source")
    assert revision and reporting_source, \
        f"fc6-tls-proxy: the public read lacks revision/reporting source: {res.body[:200]}"

    # HTTPS-terminated report ingestion is accepted through the proxy.
    proxy_run = str(uuid4())
    batch = complete_run_batch(proxy_run, proxy_psop, revision,
                               source=reporting_source,
                               reply_text=f"e2e fc6 proxy reply {run_id}")
    res = post_batch(proxy.base_url, cookie_value, batch,
                     verify_tls=True, ca_cert=tls_certs.ca)
    assert res.status == 200, \
        f"fc6-tls-proxy: the proxied report was not accepted: HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("accepted") == len(batch), \
        f"fc6-tls-proxy: the acceptance summary is wrong: {res.json}"

    # The untrusted source bypasses the proxy and ingests over plain HTTP
    # from a non-loopback address: the boundary refuses with HTTPS_REQUIRED.
    if oc_env.non_loopback_ip:
        plain_run = str(uuid4())
        plain_batch = complete_run_batch(plain_run, proxy_psop, revision,
                                        source=reporting_source,
                                        reply_text=f"e2e fc6 plain reply {run_id}")
        res = post_batch(f"http://{oc_env.non_loopback_ip}:{proxy_instance.port}",
                         cookie_value, plain_batch)
        assert res.status == 403, \
            f"fc6-tls-proxy: the plain-HTTP ingest was not refused: HTTP {res.status}: {res.body[:200]}"
        assert problem_code(res) == "HTTPS_REQUIRED", \
            f"fc6-tls-proxy: the refusal is not HTTPS_REQUIRED: {res.body[:200]}"
    else:
        _note("feature-configuration-006: OC_NON_LOOPBACK_IP is unset; the "
              "plain-HTTP HTTPS_REQUIRED refusal is not exercised")

    # Final: the proxied run, the workflow and both processes are removed.
    res = request("DELETE", proxy_instance.base_url
                  + f"{INTERNAL}/execution-records/{proxy_run}",
                  headers=[bearer_header])
    assert res.status == 200, \
        f"fc6-tls-proxy: delete run record: HTTP {res.status}: {res.body[:200]}"
    res = request("DELETE", proxy_instance.base_url + f"{INTERNAL}/workflows/{proxy_psop}",
                  headers=[cookie_header])
    assert res.status == 200, \
        f"fc6-tls-proxy: delete workflow: HTTP {res.status}: {res.body[:200]}"
    problems = proxy.shutdown()
    assert not problems, "fc6-tls-proxy: proxy shutdown problems"
    problems = proxy_instance.stop()
    assert not problems, "fc6-tls-proxy: instance stop problems"
