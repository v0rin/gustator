"""Bounded public HTTP downloads. Revalidate redirects and connect to the checked IP."""

import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx
import urllib3

from ..domain import GustatorError
from ..settings import Settings

REDIRECTS = {301, 302, 303, 307, 308}
INVALID_URL = "Use a public HTTP or HTTPS link without credentials."
FETCH_FAILED = "Could not retrieve the source. Paste its contents or supply a file."
READ_BLOCK = 64 * 1024


def public_link(value: str) -> str:
    try:
        parsed = httpx.URL(value)
        if (
            parsed.scheme not in ("https", "http")
            or not parsed.host
            or parsed.userinfo
            or parsed.port is not None
            or "\\" in value
        ):
            raise GustatorError(INVALID_URL)
        return str(parsed.copy_with(fragment=None))
    except (httpx.InvalidURL, ValueError) as exc:
        raise GustatorError(INVALID_URL) from exc


def _resolve(host: str, port: int) -> str:
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
    if not addresses or any(not addr.is_global or addr.is_multicast for addr in addresses):
        raise GustatorError(INVALID_URL)
    return str(min(addresses, key=lambda addr: addr.version))


def download(url: str, cfg: Settings) -> tuple[bytes, str, str]:
    for _ in range(cfg.max_redirects + 1):
        url = public_link(url)
        parsed = urlsplit(url)
        host = parsed.hostname
        secure = parsed.scheme == "https"
        port = 443 if secure else 80
        try:
            address = _resolve(host, port)
            if secure:
                pool = urllib3.HTTPSConnectionPool(
                    address, port, assert_hostname=host, server_hostname=host
                )
            else:
                pool = urllib3.HTTPConnectionPool(address, port)
            with (
                pool,
                pool.urlopen(
                    "GET",
                    parsed._replace(scheme="", netloc="").geturl() or "/",
                    headers={
                        "Host": parsed.netloc,
                        "User-Agent": "Gustator/0.1",
                        "Accept-Encoding": "identity",
                    },
                    preload_content=False,
                    redirect=False,
                    retries=False,
                    timeout=cfg.timeout_seconds,
                ) as response,
            ):
                if response.status in REDIRECTS and "Location" in response.headers:
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status != 200:
                    raise GustatorError(FETCH_FAILED)
                mime = response.headers.get("Content-Type")
                content_type = mime.split(";")[0].lower() if mime else ""
                data = bytearray()
                for part in response.stream(READ_BLOCK):
                    data.extend(part)
                    if len(data) > cfg.max_download_bytes:
                        raise GustatorError("Download exceeds the configured size limit.")
                return bytes(data), content_type, url
        except (OSError, ValueError, urllib3.exceptions.HTTPError) as exc:
            raise GustatorError(FETCH_FAILED) from exc
    raise GustatorError("Too many redirects. Use a direct source link.")
