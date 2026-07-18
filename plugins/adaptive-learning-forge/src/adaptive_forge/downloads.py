from __future__ import annotations

import ipaddress
import re
import socket
import urllib.parse
import urllib.request
from pathlib import Path


SUPPORTED_SUFFIXES = {".html", ".htm", ".xhtml", ".epub", ".pdf", ".docx", ".md", ".markdown", ".txt"}
CONTENT_SUFFIXES = {
    "text/html": ".html", "application/xhtml+xml": ".xhtml",
    "text/markdown": ".md", "text/plain": ".txt",
    "application/epub+zip": ".epub", "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}


def validate_public_https_url(url: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("remote sources must use a credential-free HTTPS URL")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("remote source URL may not target localhost")
    try:
        literal = ipaddress.ip_address(host)
        addresses = [literal]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(row[4][0]) for row in
                         socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)]
        except socket.gaierror as exc:
            raise ValueError(f"remote source hostname cannot be resolved: {host}") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("remote source URL resolves to a non-public address")
    return parsed


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_bytes(url: str, *, maximum_bytes: int) -> tuple[bytes, str, str]:
    validate_public_https_url(url)
    opener = urllib.request.build_opener(_SafeRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "AdaptiveLearningForge/0.3"})
    with opener.open(request, timeout=30) as response:
        validate_public_https_url(response.geturl())
        content_length = response.headers.get("Content-Length")
        if content_length and int(content_length) > maximum_bytes:
            raise ValueError(f"remote source exceeds the {maximum_bytes}-byte limit")
        chunks = []
        size = 0
        while True:
            chunk = response.read(min(1024 * 1024, maximum_bytes + 1 - size))
            if not chunk:
                break
            chunks.append(chunk); size += len(chunk)
            if size > maximum_bytes:
                raise ValueError(f"remote source exceeds the {maximum_bytes}-byte limit")
        media_type = response.headers.get_content_type().lower()
        return b"".join(chunks), media_type, response.geturl()


def download_learning_source(url: str, directory: str | Path, *, maximum_bytes: int) -> Path:
    payload, media_type, final_url = download_bytes(url, maximum_bytes=maximum_bytes)
    parsed = urllib.parse.urlparse(final_url)
    original = Path(parsed.path).name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(original).stem).strip("-.") or "source"
    suffix = Path(original).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        suffix = CONTENT_SUFFIXES.get(media_type, "")
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"unsupported remote learning-material content type: {media_type}")
    destination = Path(directory) / f"{stem}{suffix}"
    if destination.exists():
        raise ValueError(f"download destination already exists: {destination}")
    destination.write_bytes(payload)
    return destination
