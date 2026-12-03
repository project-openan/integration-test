from __future__ import annotations

import json
import os
import ssl
import subprocess
import urllib.error
import urllib.request


class HttpError(RuntimeError):
    """The HTTP transport itself failed (curl could not complete the call)."""


class HttpResult:
    """One curl response: status, raw body, parsed JSON, headers and cookies."""

    def __init__(self, status: int, body: str, set_cookies: list[str],
                 headers: dict[str, str] | None = None):
        self.status = status
        self.body = body
        self.set_cookies = set_cookies
        self.headers = {name.lower(): value for name, value in (headers or {}).items()}

    @property
    def json(self):
        if not self.body:
            return None
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    def envelope(self, key: str = "data"):
        payload = self.json
        if not isinstance(payload, dict):
            raise AssertionError(f"expected a JSON object, got HTTP {self.status}: {self.body[:300]}")
        return payload

    def header(self, name: str) -> str | None:
        """One response header (case-insensitive), value stripped."""
        return self.headers.get(name.lower())

    def cookie(self, name: str) -> str | None:
        for value in self.set_cookies:
            head = value.split(";", 1)[0].strip()
            if head.startswith(f"{name}="):
                return head[len(name) + 1:]
        return None

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"HttpResult(status={self.status}, body={self.body[:120]!r})"


def request(
    method: str,
    url: str,
    *,
    json_body=None,
    headers: list[str] | None = None,
    timeout: int = 60,
    verify_tls: bool = False,
    ca_cert: str | None = None,
    client_cert: str | None = None,
    client_key: str | None = None,
) -> HttpResult:
    """Run one HTTP call through curl and return the parsed response.

    Mirrors the repo-wide ``curl_request`` convention (``curl -k`` for the
    self-signed test deployments); ``verify_tls=True`` switches verification
    on, optionally against ``ca_cert``. JSON request bodies travel on stdin so
    large payloads never hit the command-line length limit. ``client_cert``/
    ``client_key`` add the TLS client certificate pair the mTLS profiles need.

    On a Windows host the mTLS calls run on the Python ssl stack instead of
    curl: the schannel backend can neither import a PEM certificate pair nor
    complete a handshake that signs with a client certificate (it fails with
    SEC_E_INTERNAL_ERROR over TLS 1.3 and SEC_E_ALGORITHM_MISMATCH over
    TLS 1.2), while the stdlib handles the same material fine.
    """
    if client_cert and os.name == "nt":
        return _python_request(
            method, url, json_body=json_body, headers=headers,
            timeout=timeout, verify_tls=verify_tls, ca_cert=ca_cert,
            client_cert=client_cert, client_key=client_key)
    cmd = ["curl", "-s", "-S", "-i", "-w", "\n%{http_code}",
           "--max-time", str(timeout), "-X", method]
    if os.name == "nt":
        # The Windows curl is a schannel build that fails every self-signed
        # verification with CERT_TRUST_REVOCATION_STATUS_UNKNOWN because the
        # test CAs publish no revocation information at all.
        cmd.append("--ssl-no-revoke")
    if not verify_tls:
        cmd.append("-k")
    elif ca_cert:
        cmd += ["--cacert", ca_cert]
    if client_cert:
        cmd += ["--cert", client_cert]
    if client_key:
        cmd += ["--key", client_key]
    for header in headers or []:
        cmd += ["-H", header]
    stdin = None
    if json_body is not None:
        cmd += ["-H", "Content-Type: application/json", "--data-binary", "@-"]
        stdin = json.dumps(json_body, ensure_ascii=False)
    cmd.append(url)
    return _run_curl(cmd, stdin, method, url, timeout)


def request_multipart(
    method: str,
    url: str,
    *,
    fields: list[tuple[str, str]] | None = None,
    files: list[tuple[str, str, str]] | None = None,
    headers: list[str] | None = None,
    timeout: int = 120,
    verify_tls: bool = False,
    ca_cert: str | None = None,
) -> HttpResult:
    """One ``multipart/form-data`` call: text fields plus file uploads.

    ``files`` entries are ``(form name, filesystem path, content type)``;
    curl streams the bytes itself, so binary PDFs never pass through the
    test process. The response parsing is shared with ``request``.
    """
    cmd = ["curl", "-s", "-S", "-i", "-w", "\n%{http_code}",
           "--max-time", str(timeout), "-X", method]
    if os.name == "nt":
        # See request(): schannel revocation checks reject the test CAs.
        cmd.append("--ssl-no-revoke")
    if not verify_tls:
        cmd.append("-k")
    elif ca_cert:
        cmd += ["--cacert", ca_cert]
    for header in headers or []:
        cmd += ["-H", header]
    for name, value in fields or []:
        cmd += ["-F", f"{name}={value}"]
    for name, path, content_type in files or []:
        cmd += ["-F", f"{name}=@{path};type={content_type}"]
    cmd.append(url)
    return _run_curl(cmd, None, method, url, timeout)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Mirror curl: hand 3xx answers back to the caller instead of following."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _python_request(method: str, url: str, *, json_body=None,
                    headers: list[str] | None = None, timeout: int = 60,
                    verify_tls: bool = False, ca_cert: str | None = None,
                    client_cert: str | None = None,
                    client_key: str | None = None) -> HttpResult:
    """One HTTPS call on the stdlib ssl stack (the Windows mTLS transport).

    Same contract as the curl path: no redirects, no proxy, transport
    failures raise :class:`HttpError`, and every answer (including 3xx/4xx)
    becomes one :class:`HttpResult`.
    """
    if verify_tls:
        context = ssl.create_default_context(cafile=ca_cert)
    else:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if client_cert:
        context.load_cert_chain(client_cert, client_key)
    # Loopback-only traffic: never route through an environment or system
    # proxy the host may have configured for other work.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect,
        urllib.request.HTTPSHandler(context=context),
    )
    data = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method.upper())
    if json_body is not None:
        request.add_header("Content-Type", "application/json")
    for header in headers or []:
        name, _, value = header.partition(":")
        if value:
            request.add_header(name.strip(), value.strip())
    try:
        with opener.open(request, timeout=timeout) as response:
            return _python_result(response.status, response.headers,
                                  response.read())
    except urllib.error.HTTPError as exc:
        with exc:
            return _python_result(exc.code, exc.headers, exc.read())
    except (urllib.error.URLError, ssl.SSLError, OSError) as exc:
        detail = getattr(exc, "reason", None) or exc
        raise HttpError(f"{method} {url} failed: {type(exc).__name__}: "
                        f"{detail}") from exc


def _python_result(status: int, headers_obj, body_bytes: bytes) -> HttpResult:
    headers: dict[str, str] = {}
    set_cookies: list[str] = []
    for name, value in headers_obj.items():
        headers.setdefault(name, value)
        if name.lower() == "set-cookie":
            set_cookies.append(value)
    body = body_bytes.decode("utf-8", errors="replace") if body_bytes else ""
    return HttpResult(status, body, set_cookies, headers)


def _run_curl(cmd: list[str], stdin: str | None, method: str, url: str,
              timeout: int) -> HttpResult:
    try:
        proc = subprocess.run(
            cmd, input=stdin, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout + 15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HttpError(f"curl {method} {url} failed: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise HttpError(f"curl {method} {url} exited {proc.returncode}: {detail}")
    return _parse_output(proc.stdout)


def _parse_output(raw: str) -> HttpResult:
    head, _, status_text = raw.rpartition("\n")
    try:
        status = int(status_text.strip())
    except ValueError:
        status = 0
    headers_blob, _, body = head.partition("\r\n\r\n")
    if not body and "\n\n" in head and "\r\n" not in head:
        # A server that answers with bare LF line endings (rare, but the
        # parse must not silently glue headers into the body).
        headers_blob, _, body = head.partition("\n\n")
    set_cookies = []
    headers = {}
    for line in headers_blob.splitlines():
        if ":" not in line:
            continue
        name, _, value = line.partition(":")
        name, value = name.strip(), value.strip()
        headers.setdefault(name, value)
        if name.lower() == "set-cookie":
            set_cookies.append(value)
    return HttpResult(status, body.strip("\n"), set_cookies, headers)
