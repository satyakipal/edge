"""Reads the certificate that a domain shows, by connecting to it the way a browser does."""
import ipaddress
import logging
import socket
import ssl
from typing import Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import ExtensionOID, NameOID

log = logging.getLogger(__name__)
TIMEOUT = 6    # seconds for one address
ADDRESSES = 3  # addresses tried for one domain
OLD_SETUP = "The domain uses an outdated or unusual TLS setup."


class CertificateError(RuntimeError):
    pass


def _strict(ca_file: str) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if ca_file:
        try:
            context.load_verify_locations(ca_file)
        except (OSError, ssl.SSLError) as exc:
            log.warning("agent.ca_file could not be used: %s", exc)
    return context


def _lax() -> ssl.SSLContext:
    """For reading a certificate that is expired, not trusted or behind old TLS. Nothing is sent over it."""
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    try:
        context.minimum_version = ssl.TLSVersion.TLSv1
        context.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError):
        pass  # not allowed on this system, so the usual rules stay
    return context


def _addresses(name: str, port: int) -> list:
    try:
        found = list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(name, port, proto=socket.IPPROTO_TCP)))
    except (OSError, UnicodeError):
        raise CertificateError("The name was not found from the Edge server.")
    if any(ipaddress.ip_address(ip.split("%")[0]).is_link_local for ip in found):
        raise CertificateError("That address is not a domain Edge can read.")
    return found[:ADDRESSES]


def _handshake(address: str, port: int, name: str, context: ssl.SSLContext) -> bytes:
    with socket.create_connection((address, port), timeout=TIMEOUT) as raw:
        with context.wrap_socket(raw, server_hostname=name) as secure:
            return secure.getpeercert(binary_form=True)


def read(name: str, port: int = 443, ca_file: str = "") -> dict:
    """The details of the certificate. Raises CertificateError with a message for the person."""
    for address in _addresses(name, port):
        problem = ""
        try:
            try:
                der = _handshake(address, port, name, _strict(ca_file))
            except ssl.SSLError as exc:
                problem = getattr(exc, "verify_message", "") or OLD_SETUP
                der = _handshake(address, port, name, _lax())
        except ssl.SSLError:
            raise CertificateError("The domain answered on port %d, but did not show a certificate." % port)
        except OSError:
            continue
        return dict(parse(der), problem=problem, address=address)
    raise CertificateError("Edge could not connect to port %d." % port)


def _name(name: x509.Name, *kinds) -> str:
    for kind in kinds:
        found = name.get_attributes_for_oid(kind)
        if found:
            return str(found[0].value)
    return name.rfc4514_string()


def _alternatives(cert: x509.Certificate) -> list:
    try:
        names = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
    except x509.ExtensionNotFound:
        return []
    return [str(n.value) for n in names if isinstance(n, (x509.DNSName, x509.IPAddress))]


def _key(cert: x509.Certificate) -> str:
    key = cert.public_key()
    kind = type(key).__name__.lstrip("_").replace("PublicKey", "").replace("EllipticCurve", "EC")
    size: Optional[int] = getattr(key, "key_size", None)
    return "%s, %d bits" % (kind, size) if size else kind


def parse(der: bytes) -> dict:
    try:
        cert = x509.load_der_x509_certificate(der)
        return {
            "subject": _name(cert.subject, NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME),
            "issuer": _name(cert.issuer, NameOID.ORGANIZATION_NAME, NameOID.COMMON_NAME),
            "issuer_name": _name(cert.issuer, NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME),
            "starts": cert.not_valid_before_utc, "expires": cert.not_valid_after_utc,
            "names": _alternatives(cert)[:200], "serial": "%X" % cert.serial_number, "key": _key(cert),
            "fingerprint": cert.fingerprint(hashes.SHA256()).hex(":").upper()}
    except Exception as exc:  # a certificate can be broken in many ways
        log.warning("A certificate could not be read: %s", exc)
        raise CertificateError("The domain showed a certificate that Edge cannot read.")
