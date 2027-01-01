"""HTTP(S) retrieval for the public-web-only email extractor.

Resolve and validate every hop; connect only to a validated numerical address.
Network-level egress restrictions remain an independent defence in depth.
"""
from dataclasses import dataclass
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit, urlunsplit

import certifi
import idna
import requests
import urllib3


class UnsafeDestination(ValueError):
    """The destination is outside the public HTTP(S) policy."""


# IPv6 transition networks can encode or translate to a non-public IPv4 target.
_TRANSITION_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    '64:ff9b::/96', '64:ff9b:1::/48', '2001::/23', '2002::/16', '3fff::/20',
))
_SPECIAL_V4 = tuple(ipaddress.ip_network(n) for n in ('192.0.0.0/24', '192.0.2.0/24', '198.18.0.0/15', '198.51.100.0/24', '203.0.113.0/24', '240.0.0.0/4'))
_REDIRECTS = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5


def _public_ip(raw):
    if '%' in raw:
        return False
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.version == 4 and any(address in n for n in _SPECIAL_V4):
        return False
    if address.version == 6 and (address not in ipaddress.ip_network('2000::/3') or any(address in n for n in _TRANSITION_NETWORKS)):
        return False
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not address.is_unspecified and not address.is_loopback and not address.is_link_local)


@dataclass(frozen=True)
class Destination:
    url: str
    scheme: str
    hostname: str
    port: int
    authority: str
    target: str
    address: str


def resolve_public_url(url):
    """Validate the authority and resolve all addresses before a connection."""
    if not isinstance(url, str) or any(ord(c) < 32 or ord(c) == 127 for c in url) or url != url.strip() or '\\' in url:
        raise UnsafeDestination('URL no válida para consulta pública')
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ('http', 'https') or not parts.hostname or parts.username is not None or parts.password is not None:
            raise UnsafeDestination('Solo se permiten URLs HTTP(S) públicas sin credenciales')
        port = parts.port if parts.port is not None else (443 if scheme == 'https' else 80)
        if port != (443 if scheme == 'https' else 80):
            raise UnsafeDestination('Solo se permiten los puertos web estándar')
        host = parts.hostname.rstrip('.').lower()
        if ' ' in parts.netloc:
            raise UnsafeDestination('Autoridad HTTP no válida')
        if '%' in host or not host:
            raise UnsafeDestination('Nombre de servidor no válido')
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is None:
            host = idna.encode(host, uts46=True, std3_rules=True).decode('ascii')
            if '.' not in host or not all(label and len(label) <= 63 and label[0] != '-' and label[-1] != '-' and all(c.isascii() and (c.isalnum() or c == '-') for c in label) for label in host.split('.')):
                raise UnsafeDestination('Se requiere un nombre de dominio público')
            # An absolute DNS query avoids search-domain expansion.
            infos = socket.getaddrinfo(host + '.', port, type=socket.SOCK_STREAM)
            if any(info[0] == socket.AF_INET6 and info[4][3] for info in infos):
                raise UnsafeDestination('Destino IPv6 con ámbito no permitido')
            addresses = list(dict.fromkeys(info[4][0] for info in infos))
        else:
            addresses = [str(literal)]
        if not addresses or any(not _public_ip(a) for a in addresses):
            raise UnsafeDestination('Destino no permitido para consulta pública')
        # Prefer IPv4 where available (some deployment networks are IPv4-only).
        address = sorted(addresses, key=lambda a: ipaddress.ip_address(a).version)[0]
        authority = f'[{host}]' if ':' in host else host
        target = requests.utils.requote_uri(parts.path or '/')
        if parts.query:
            target += '?' + requests.utils.requote_uri(parts.query)
        normalized = urlunsplit((scheme, authority, parts.path or '/', parts.query, ''))
        return Destination(normalized, scheme, host, port, authority, target, address)
    except (OSError, UnicodeError, ValueError) as exc:
        if isinstance(exc, UnsafeDestination):
            raise
        raise UnsafeDestination('No se pudo validar el destino público') from exc


@dataclass(frozen=True)
class PublicResponse:
    status_code: int
    text: str
    url: str

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'HTTP {self.status_code}')


def _pool(dest):
    if dest.scheme == 'https':
        # TLS still verifies the original domain; only the network address is pinned.
        return urllib3.HTTPSConnectionPool(dest.address, port=dest.port,
            cert_reqs='CERT_REQUIRED', ca_certs=certifi.where(),
            server_hostname=dest.hostname, assert_hostname=dest.hostname)
    return urllib3.HTTPConnectionPool(dest.address, port=dest.port)


def public_get(url, *, timeout, user_agent):
    """Follow a small number of redirects, revalidating and pinning each hop."""
    for hop in range(MAX_REDIRECTS + 1):
        dest = resolve_public_url(url)
        pool = _pool(dest)
        response = None
        try:
            response = pool.urlopen('GET', dest.target, headers={
                'Host': dest.authority, 'User-Agent': user_agent,
                'Accept': '*/*', 'Accept-Encoding': 'gzip, deflate',
            }, timeout=urllib3.Timeout(connect=timeout, read=timeout),
              redirect=False, retries=False, preload_content=False)
            if response.status in _REDIRECTS:
                location = response.headers.get('Location')
                if not location or any(ord(c) < 32 or ord(c) == 127 for c in location) or '\\' in location or hop == MAX_REDIRECTS:
                    raise UnsafeDestination('Redirección pública no válida o demasiado larga')
                url = urljoin(dest.url, location)
                continue
            # Use Requests' existing response decoding behaviour for extracted HTML.
            decoded = requests.Response()
            decoded._content = response.data
            decoded.headers.update(response.headers)
            decoded.encoding = requests.utils.get_encoding_from_headers(decoded.headers)
            return PublicResponse(response.status, decoded.text, dest.url)
        finally:
            if response is not None:
                response.close()
            pool.close()
    raise UnsafeDestination('Demasiadas redirecciones')
