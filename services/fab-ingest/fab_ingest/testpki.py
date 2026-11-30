"""Throw-away PKI for TLS tests (needs `cryptography`, in the dev extra). Never used at runtime."""

import ipaddress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from fab_ingest.tls import TlsConfig


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _write(path: Path, key, cert) -> None:
    path.with_suffix(".key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    path.with_suffix(".crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _cert(subject, issuer, key, signer, *, ca: bool, san: bool):
    now = datetime.now(UTC)
    b = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if san:
        b = b.add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
    return b.sign(signer, hashes.SHA256())


def make_pki(d: Path, name: str = "ca") -> dict[str, TlsConfig]:
    """One CA, one tool cert, one host cert -> {'host': cfg, 'tool': cfg}; each trusts that CA."""
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _cert(name, name, ca_key, ca_key, ca=True, san=False)
    _write(d / f"{name}", ca_key, ca)
    out = {}
    for role in ("host", "tool"):
        k = ec.generate_private_key(ec.SECP256R1())
        c = _cert(f"{name}-{role}", name, k, ca_key, ca=False, san=True)
        _write(d / f"{name}-{role}", k, c)
        out[role] = TlsConfig(
            ca_file=str(d / f"{name}.crt"),
            cert_file=str(d / f"{name}-{role}.crt"),
            key_file=str(d / f"{name}-{role}.key"),
        )
    return out
