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

"""Generate the disposable TLS material for the transport-auth e2e profiles.

Runs under the driver interpreter (``cryptography`` is part of the
orchestration-center dependency set; the pytest process stays stdlib-only)::

    python gen_certs.py --out-dir <dir> [--ip 127.0.0.1] [--validity-days 365]

Writes, in PEM form:

- ``trust.cer``            the test CA the spawned center trusts (ssl_ca_certs)
- ``server.cer``           server certificate for the loopback test IPs
- ``server_key.pem``       its private key, PKCS8-encrypted with the file
  password below (the product's startup validator refuses unencrypted keys
  and weak key passwords, so the e2e material mirrors a real deployment)
- ``cert_pwd``             the key password file (ssl_keyfile_password)
- ``client_valid.cer``     a client certificate signed by the test CA
- ``client_valid_key.pem`` its private key
- ``foreign_ca.cer``       a second, independent CA
- ``client_foreign.cer``   a client certificate the test CA never signed
- ``client_foreign_key.pem`` its private key

The mTLS cases assert both sides of the boundary: a valid client certificate
is accepted, and a certificate from outside the configured CA is refused.
The transport difference is handled in ``utils/http.py``: a Windows host
signs mTLS calls with the Python ssl stack (its schannel curl cannot), so
the PEM pair is the only client material every platform needs.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
from pathlib import Path

# The disposable server-key password (>= 8 chars and three character classes,
# satisfying common/cert/cert_validator.py PrivateKeyValidator). It guards
# throwaway test material only and travels with the generated directory.
KEY_PASSWORD = "E2eFc6Certpass2026"


def _build(config) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    out = Path(config.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)

    def make_pair(cn, ca=False, issuer_cert=None, issuer_key=None, san_ips=(),
                  san_dns=(), eku=None):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer_cert.subject if issuer_cert else subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=config.validity_days))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=not ca, data_encipherment=False,
                key_agreement=False, key_cert_sign=ca, crl_sign=ca,
                encipher_only=False, decipher_only=False), critical=True)
        )
        if san_ips or san_dns:
            builder = builder.add_extension(x509.SubjectAlternativeName([
                *(x509.IPAddress(ipaddress.ip_address(address)) for address in san_ips),
                *(x509.DNSName(name) for name in san_dns),
            ]), critical=False)
        if eku:
            from cryptography.x509.oid import ExtendedKeyUsageOID
            builder = builder.add_extension(
                x509.ExtendedKeyUsage({
                    "server": [ExtendedKeyUsageOID.SERVER_AUTH],
                    "client": [ExtendedKeyUsageOID.CLIENT_AUTH],
                    "both": [ExtendedKeyUsageOID.SERVER_AUTH,
                             ExtendedKeyUsageOID.CLIENT_AUTH],
                }[eku]), critical=False)
        cert = builder.sign(issuer_key or key, hashes.SHA256())
        return cert, key

    def write(path: Path, cert=None, key=None, key_password: bytes | None = None):
        parts = []
        if cert is not None:
            parts.append(cert.public_bytes(serialization.Encoding.PEM))
        if key is not None:
            if key_password is not None:
                parts.append(key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.BestAvailableEncryption(key_password)))
            else:
                parts.append(key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.TraditionalOpenSSL,
                    serialization.NoEncryption()))
        path.write_bytes(b"".join(parts))

    ca_cert, ca_key = make_pair("e2e-batch-b-test-ca", ca=True)
    write(out / "trust.cer", cert=ca_cert)
    server_cert, server_key = make_pair(
        "e2e-center", issuer_cert=ca_cert, issuer_key=ca_key,
        san_ips=config.ip or ["127.0.0.1"], eku="server")
    write(out / "server.cer", cert=server_cert)
    # The startup validator requires an encrypted key plus a compliant
    # password file, exactly like a production deployment.
    write(out / "server_key.pem", key=server_key,
          key_password=KEY_PASSWORD.encode())
    (out / "cert_pwd").write_text(KEY_PASSWORD, encoding="utf-8")

    valid_cert, valid_key = make_pair(
        "e2e-valid-client", issuer_cert=ca_cert, issuer_key=ca_key, eku="client")
    write(out / "client_valid.cer", cert=valid_cert)
    write(out / "client_valid_key.pem", key=valid_key)

    foreign_ca_cert, foreign_ca_key = make_pair("e2e-foreign-ca", ca=True)
    write(out / "foreign_ca.cer", cert=foreign_ca_cert)
    foreign_cert, foreign_key = make_pair(
        "e2e-foreign-client", issuer_cert=foreign_ca_cert,
        issuer_key=foreign_ca_key, eku="client")
    write(out / "client_foreign.cer", cert=foreign_cert)
    write(out / "client_foreign_key.pem", key=foreign_key)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--ip", action="append", default=[],
                        help="server certificate IP SAN (repeatable)")
    parser.add_argument("--validity-days", type=int, default=365)
    config = parser.parse_args()
    _build(config)
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
