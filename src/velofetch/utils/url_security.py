import ipaddress
import re
from urllib.parse import urlparse

import dns.asyncresolver
import tldextract

from velofetch.domain.entities.errors import UnsafeUrlError
from velofetch.domain.entities.media import Platform

_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def extract_clean_url(raw_input: str) -> str:
    """Pull the first HTTP(S) URL out of messy mobile share text."""
    match = _URL_PATTERN.search(raw_input.strip())
    if not match:
        raise UnsafeUrlError("No valid HTTP or HTTPS URL found in input.")
    return match.group(0).rstrip(".,);]")


def detect_platform(url: str) -> Platform:
    ext = tldextract.extract(url)
    domain = f"{ext.domain}.{ext.suffix}".lower()

    if domain in {"tiktok.com", "vt.tiktok.com", "vm.tiktok.com"}:
        return Platform.TIKTOK
    if domain in {"instagram.com", "instagr.am"}:
        return Platform.INSTAGRAM
    if domain in {"youtube.com", "youtu.be"}:
        return Platform.YOUTUBE
    if domain in {"facebook.com", "fb.watch", "fb.com"}:
        return Platform.FACEBOOK
    if domain in {"twitter.com", "x.com", "t.co"}:
        return Platform.TWITTER
    return Platform.GENERIC


def extract_registered_domain(url: str) -> str:
    ext = tldextract.extract(url)
    return f"{ext.domain}.{ext.suffix}".lower() if ext.suffix else ext.domain.lower()


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def validate_public_url(raw_input: str) -> str:
    """Normalize URL and verify DNS does not resolve to internal/private IPs."""
    url = extract_clean_url(raw_input)
    parsed = urlparse(url)

    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise UnsafeUrlError("Only public HTTP/HTTPS URLs are supported.")

    hostname = parsed.hostname.lower()
    if hostname in {"localhost", "0.0.0.0"} or hostname.endswith(".local"):
        raise UnsafeUrlError("Local or internal hostnames are forbidden.")

    try:
        if _is_forbidden_ip(hostname):
            raise UnsafeUrlError("Private or reserved IP addresses are forbidden.")
        return url
    except ValueError:
        pass

    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = 3.0
    try:
        answers = await resolver.resolve(hostname, "A")
        for rdata in answers:
            if _is_forbidden_ip(rdata.to_text()):
                raise UnsafeUrlError(
                    "Domain resolves to a private or internal IP range."
                )
    except UnsafeUrlError:
        raise
    except Exception as exc:
        raise UnsafeUrlError(f"Could not resolve hostname '{hostname}'.") from exc

    return url
