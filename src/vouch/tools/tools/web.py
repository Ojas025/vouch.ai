"""Provide the web module."""

import asyncio
import contextlib
import hashlib
import ipaddress
import os
import re
import shutil
import signal
import struct
import tempfile
import unicodedata
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse, urlsplit
from uuid import UUID

import httpx
from pydantic import AnyHttpUrl, BaseModel, Field, TypeAdapter, ValidationError
from tavily import (
    AsyncTavilyClient,
    BadRequestError,
    InvalidAPIKeyError,
    MissingAPIKeyError,
    UsageLimitExceededError,
)
from tavily.errors import ForbiddenError

from vouch.artifacts import persist_artifact
from vouch.config import settings
from vouch.db.session import SessionLocal
from vouch.logger import get_logger
from vouch.observability.context import investigation_id as correlation_investigation_id
from vouch.observability.context import node_execution_id as correlation_node_execution_id
from vouch.observability.context import tool_call_id as correlation_tool_call_id
from vouch.preprocessing.models import Modality
from vouch.security import Provenance, TrustLevel
from vouch.utils import uuid7

logger = get_logger(__name__)

# ================================= WEB INSPECT ================================================


class UrlPolicyVerdict(StrEnum):
    """Represent UrlPolicyVerdict."""

    OK = "ok"
    INVALID_SYNTAX = "invalid_syntax"
    UNSUPPORTED_SCHEME = "unsupported_scheme"
    NON_STANDARD_PORT = "non_standard_port"
    BLOCKED_PRIVATE_IP = "blocked_private_ip"
    BLOCKED_DNS_FAILURE = "blocked_dns_failure"
    MAX_HOPS_EXCEEDED = "max_hops_exceeded"
    ERROR = "error"


MAX_URL_LENGTH = 2048
ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {80, 443}


async def validate_url(raw_url: str) -> tuple[UrlPolicyVerdict, str | None]:  # noqa: C901,PLR0912
    """Validate a URL canonically and perform a pre-flight DNS check.

    Rejects parser-differential vectors: backslashes, whitespace, control chars, userinfo.
    Enforces ports 80/443 and verifies host against global IPs.
    """
    if not raw_url or len(raw_url) > MAX_URL_LENGTH:
        return UrlPolicyVerdict.INVALID_SYNTAX, None

    # Reject control chars, newlines, tabs, backslashes, and whitespace
    if any(c in raw_url for c in " \t\r\n\\"):
        return UrlPolicyVerdict.INVALID_SYNTAX, None

    try:
        p = urlparse(raw_url)
    except Exception:  # noqa: BLE001
        return UrlPolicyVerdict.INVALID_SYNTAX, None

    if p.scheme not in ALLOWED_SCHEMES:
        return UrlPolicyVerdict.UNSUPPORTED_SCHEME, None

    # Disallow userinfo (e.g. http://user:pass@evil.com)
    if p.username or p.password:
        return UrlPolicyVerdict.INVALID_SYNTAX, None

    if not p.hostname:
        return UrlPolicyVerdict.INVALID_SYNTAX, None

    try:
        port = p.port
    except ValueError:
        return UrlPolicyVerdict.INVALID_SYNTAX, None

    if port is not None and port not in ALLOWED_PORTS:
        return UrlPolicyVerdict.NON_STANDARD_PORT, None

    # Pre-flight DNS & IP check
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(p.hostname, None)
    except OSError:
        return UrlPolicyVerdict.BLOCKED_DNS_FAILURE, None

    for *_, sockaddr in infos:
        try:
            ip = ipaddress.ip_address(sockaddr[0])
            if ip.version == 6 and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            if not ip.is_global:  # noqa: SCT102
                return UrlPolicyVerdict.BLOCKED_PRIVATE_IP, None
        except ValueError:
            return UrlPolicyVerdict.INVALID_SYNTAX, None

    return UrlPolicyVerdict.OK, p.geturl()


class RedirectHop(BaseModel):
    """Represent RedirectHop."""

    url: str
    status_code: int
    location: str | None = None


MAX_REDIRECTS = 10


class WebInspectArgs(BaseModel):
    """Represent WebInspectArgs."""

    url: str


class WebInspectOutput(BaseModel):
    """Represent WebInspectOutput."""

    initial_url: str
    final_url: str
    blocked_at: str | None = None
    final_status: int | None = None
    safety_status: UrlPolicyVerdict = UrlPolicyVerdict.OK
    hops: list[RedirectHop] = []
    trust: TrustLevel = TrustLevel.DETERMINISTIC
    provenance: Provenance | None = None
    error: str | None = None


MAX_REDIRECTS = 8
REDIRECTS = {301, 302, 303, 307, 308}


async def web_inspect(args: WebInspectArgs) -> WebInspectOutput:
    """Inspect a URL and trace redirections with SSRF prevention and hop limits."""
    hops: list[RedirectHop] = []
    curr = args.url

    async with httpx.AsyncClient(
        follow_redirects=False, trust_env=False, timeout=httpx.Timeout(5.0)
    ) as client:
        try:
            async with asyncio.timeout(15):
                for _ in range(MAX_REDIRECTS + 1):
                    verdict, canonical_url = await validate_url(curr)

                    if verdict != UrlPolicyVerdict.OK:
                        return WebInspectOutput(
                            initial_url=args.url[:MAX_URL_LENGTH],
                            final_url=curr[:MAX_URL_LENGTH],
                            safety_status=verdict,
                            blocked_at=curr[:MAX_URL_LENGTH]
                            if verdict == UrlPolicyVerdict.BLOCKED_PRIVATE_IP
                            else None,
                            hops=hops,
                            error=verdict.value
                            if verdict != UrlPolicyVerdict.BLOCKED_PRIVATE_IP
                            else None,
                        )

                    assert canonical_url is not None  # noqa: S101
                    curr = canonical_url

                    # Stream response to inspect headers without buffering full response body
                    async with client.stream("GET", curr) as r:
                        location = r.headers.get("location")
                        truncated_loc = location[:MAX_URL_LENGTH] if location else None

                        hops.append(
                            RedirectHop(
                                url=curr[:MAX_URL_LENGTH],
                                status_code=r.status_code,
                                location=truncated_loc,
                            )
                        )

                        if r.status_code in REDIRECTS and location:
                            curr = urljoin(curr, location)
                            continue

                        return WebInspectOutput(
                            initial_url=args.url[:MAX_URL_LENGTH],
                            final_url=curr[:MAX_URL_LENGTH],
                            hops=hops,
                            final_status=r.status_code,
                            trust=TrustLevel.DETERMINISTIC,
                            provenance=Provenance(
                                producer_type="SERVICE",
                                producer_id="vouch_web_inspect",
                                tool_name="web_inspect",
                                tool_version="1.0",
                                observed_at=datetime.now(UTC),
                            ),
                        )

                return WebInspectOutput(
                    safety_status=UrlPolicyVerdict.MAX_HOPS_EXCEEDED,
                    initial_url=args.url[:MAX_URL_LENGTH],
                    final_url=curr[:MAX_URL_LENGTH],
                    hops=hops,
                )

        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError) as e:
            return WebInspectOutput(
                safety_status=UrlPolicyVerdict.ERROR,
                final_url=curr[:MAX_URL_LENGTH],
                initial_url=args.url[:MAX_URL_LENGTH],
                hops=hops,
                error=type(e).__name__,
            )


# ================================= EXTRACT PAGE CONTENT ================================================

OBSCURA_SEMAPHORE = asyncio.Semaphore(3)
PAGE_LOADED_PATTERN = re.compile(r'^Page loaded:\s*(https?://[^\s]+)\s*-\s*"(.*)"')
MAX_STDOUT_BYTES = 512 * 1024
MAX_STDERR_BYTES = 64 * 1024


async def _run_obscura_safe(
    cmd_args: list[str], target_url: str, timeout_secs: float = 20.0
) -> tuple[int, str, str, str, str | None]:
    """Run Obscura in an isolated process group with a sanitized environment.

    Returns: (returncode, stdout_content, stderr_clean, final_url, page_title).
    """
    clean_env = {
        "PATH": "/home/ojas/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": "/tmp",  # noqa: S108
    }

    async with OBSCURA_SEMAPHORE:
        full_args = [str(settings.obscura_path or "obscura"), "fetch", *cmd_args, "--", target_url]
        proc = await asyncio.create_subprocess_exec(
            *full_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=clean_env,
            start_new_session=True,  # Isolate in own process group for clean killpg
        )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=timeout_secs
            )
        except (TimeoutError, asyncio.CancelledError):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()  # noqa: SCT102
            raise TimeoutError("Obscura execution timed out") from None

        stdout_str = stdout_bytes[:MAX_STDOUT_BYTES].decode(errors="replace")
        stderr_str = stderr_bytes[:MAX_STDERR_BYTES].decode(errors="replace")

        # Parse Page loaded line from stderr (where Obscura prints status lines)
        final_url = None
        page_title = None
        for line in stderr_str.splitlines():
            m = PAGE_LOADED_PATTERN.match(line.strip())
            if m:
                final_url = m.group(1)
                page_title = m.group(2)
                break

        # Strip unrendered bidi controls and invisible format markers from stdout content
        clean_content = "".join(
            c for c in stdout_str if unicodedata.category(c) not in ("Cf", "Cs")
        )

        return (  # ty: ignore[unsound-return]
            proc.returncode or 0,
            clean_content,
            stderr_str,
            final_url or target_url,
            page_title,
        )


class ExtractPageContentArgs(BaseModel):
    """Represent ExtractPageContentArgs."""

    url: str


class ExtractedLink(BaseModel):
    """Represent ExtractedLink."""

    url: str
    text: str | None = None
    derived_from: str
    trust: TrustLevel = TrustLevel.UNTRUSTED_ARTIFACT
    provenance: Provenance | None = None


class ExtractPageContentOutput(BaseModel):
    """Represent ExtractPageContentOutput."""

    url: str
    final_url: str | None = None
    page_title: str | None = None
    markdown_content: str | None = None
    is_empty_render: bool = False
    links: list[ExtractedLink] = []
    trust: TrustLevel = TrustLevel.UNTRUSTED_ARTIFACT
    provenance: Provenance | None = None
    error: str | None = None


# Bounded to prevent ReDoS on catastrophic attacker-controlled input
MARKDOWN_LINK_PATTERN = re.compile(r"\[([^\]\n]{1,200})\]\(([^\s\)\n]{1,2048})\)")
RAW_URL_REGEX = re.compile(r'https?://[^\s<>"\'\)]{1,2048}')

MAX_PAGE_CONTENT_CHARS = 100_000
MAX_EXTRACTED_LINKS = 50


def extract_links_from_markdown(content: str, base_url: str) -> list[ExtractedLink]:  # noqa: C901
    """Extract and normalize links from Markdown content with ReDoS protection."""
    content = content[:MAX_PAGE_CONTENT_CHARS]
    seen_urls: set[str] = set()
    extracted: list[ExtractedLink] = []

    def _normalize(target: str) -> str | None:
        target = target.strip().rstrip(".,;:!?)]}'\"")

        if not target or target.startswith(("javascript:", "mailto:", "tel:", "#")):
            return None

        target = urljoin(base_url, target)
        target, _ = urldefrag(target)
        parsed = urlparse(target)

        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None

        return target[:MAX_URL_LENGTH]

    # 1. Parse markdown links: [anchor text](url)
    if "]" in content:
        for match in MARKDOWN_LINK_PATTERN.finditer(content):
            if len(extracted) >= MAX_EXTRACTED_LINKS:
                break

            text = match.group(1).strip()[:200]
            clean = _normalize(match.group(2))

            if clean and clean not in seen_urls:
                seen_urls.add(clean)

                extracted.append(
                    ExtractedLink(
                        url=clean,
                        text=text or None,
                        derived_from=base_url,
                        trust=TrustLevel.UNTRUSTED_ARTIFACT,
                        provenance=Provenance(
                            producer_type="SERVICE",
                            producer_id="obscura",
                            tool_name="extract_page_content",
                            tool_version="1.0",
                            observed_at=datetime.now(UTC),
                        ),
                    )
                )

    # 2. Parse any raw unlinked URLs
    for match in RAW_URL_REGEX.finditer(content):
        if len(extracted) >= MAX_EXTRACTED_LINKS:
            break

        clean = _normalize(match.group(0))

        if clean and clean not in seen_urls:
            seen_urls.add(clean)
            extracted.append(
                ExtractedLink(
                    url=clean,
                    text=None,
                    derived_from=base_url,
                    trust=TrustLevel.UNTRUSTED_ARTIFACT,
                    provenance=Provenance(
                        producer_type="SERVICE",
                        producer_id="obscura",
                        tool_name="extract_page_content",
                        tool_version="1.0",
                        observed_at=datetime.now(UTC),
                    ),
                )
            )

    return extracted


async def extract_page_content(args: ExtractPageContentArgs) -> ExtractPageContentOutput:
    """Extract page content and links safely via Obscura with adaptive settle."""
    verdict, canonical_url = await validate_url(args.url)

    if verdict != UrlPolicyVerdict.OK:
        return ExtractPageContentOutput(url=args.url, error=verdict.value)

    assert canonical_url is not None  # noqa: S101

    try:
        rc, content, stderr, final_url, title = await _run_obscura_safe(
            ["--dump", "markdown"], canonical_url, timeout_secs=20.0
        )

        if rc != 0:
            logger.warning(
                "Obscura content extraction failed (rc=%s): %s",
                rc,
                stderr[:500],
                extra={
                    "event": "web.content_extraction_failed",
                    "component": "tools.web",
                    "return_code": rc,
                    "error_category": "obscura",
                    "outcome": "failure",
                },
            )
            return ExtractPageContentOutput(url=args.url, error=f"obscura_failed_{rc}")

        # Post-execution validation on final landing URL
        final_verdict, verified_final_url = await validate_url(final_url)
        if final_verdict != UrlPolicyVerdict.OK:
            return ExtractPageContentOutput(
                url=args.url, error=f"redirect_blocked_{final_verdict.value}"
            )

        assert verified_final_url is not None  # noqa: S101
        is_empty = len(content.strip()) < 30
        links = extract_links_from_markdown(content, verified_final_url)

        return ExtractPageContentOutput(
            url=args.url,
            final_url=verified_final_url,
            page_title=title,
            markdown_content=content,
            is_empty_render=is_empty,
            links=links,
            trust=TrustLevel.UNTRUSTED_ARTIFACT,
            provenance=Provenance(
                producer_type="SERVICE",
                producer_id="obscura",
                tool_name="extract_page_content",
                tool_version="1.0",
                observed_at=datetime.now(UTC),
            ),
        )

    except TimeoutError:
        return ExtractPageContentOutput(url=args.url, error="timeout")
    except Exception as e:
        logger.exception(
            "extract_page_content error",
            extra={
                "event": "web.content_extraction_error",
                "component": "tools.web",
                "error_category": type(e).__name__,
                "outcome": "failure",
            },
        )
        return ExtractPageContentOutput(url=args.url, error=type(e).__name__)


# =================================== SCREENSHOT PAGE ==============================================

PNG_HEADER = b"\x89PNG\r\n\x1a\n"


def _validate_png(data: bytes) -> tuple[int, int] | None:
    """Validate PNG signature and parse dimensions from IHDR chunk."""
    if len(data) < 24 or not data.startswith(PNG_HEADER):
        return None

    width, height = struct.unpack(">II", data[16:24])

    if width == 0 or height == 0 or width > 8192 or height > 8192:
        return None

    return width, height


def _get_artifacts_dir() -> Path:
    """Lazily resolve and create artifacts storage directory."""
    project_root = Path(__file__).resolve().parents[4]
    artifacts_dir = project_root / "data" / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    return artifacts_dir


async def _persist_screenshot_artifact(path: Path) -> UUID | None:
    """Record the captured screenshot in the artifact ledger.

    Only runs when correlation context is bound (real tool dispatch), so direct
    calls without an investigation skip persistence instead of failing.
    """
    investigation = correlation_investigation_id.get()
    tool_call = correlation_tool_call_id.get()
    if not investigation or not tool_call:
        return None

    node_execution = correlation_node_execution_id.get()
    async with SessionLocal() as session, session.begin():
        return await persist_artifact(
            session=session,
            file_path=path,
            investigation_id=UUID(investigation),
            acquisition_type="discovered",
            primary_source_type="tool_call",
            modality=Modality.IMAGE.value,
            mime_type="image/png",
            source_tool_call_id=UUID(tool_call),
            node_execution_id=UUID(node_execution) if node_execution else None,
        )


class ScreenshotPageArgs(BaseModel):
    """Represent ScreenshotPageArgs."""

    url: str


class ScreenshotPageOutput(BaseModel):
    """Represent ScreenshotPageOutput."""

    url: str
    artifact_id: str | None = None
    artifact_handle: str | None = None
    sha256_digest: str | None = None
    file_size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    trust: TrustLevel = TrustLevel.UNTRUSTED_ARTIFACT
    provenance: Provenance | None = None
    error: str | None = None


async def screenshot_page(args: ScreenshotPageArgs) -> ScreenshotPageOutput:
    """Capture page screenshot with PNG header verification and content-addressed storage."""
    verdict, canonical_url = await validate_url(args.url)

    if verdict != UrlPolicyVerdict.OK:
        return ScreenshotPageOutput(url=args.url, error=verdict.value)

    assert canonical_url is not None  # noqa: S101

    with tempfile.TemporaryDirectory(prefix="vouch_scr_") as tmpdir:
        temp_png = Path(tmpdir) / "capture.png"

        try:
            rc, _, stderr, final_url, _ = await _run_obscura_safe(
                ["-s", str(temp_png)], canonical_url, timeout_secs=20.0
            )

            if rc != 0 or not temp_png.exists():
                logger.warning(
                    "Obscura screenshot failed (rc=%s): %s",
                    rc,
                    stderr[:500],
                    extra={
                        "event": "web.screenshot_failed",
                        "component": "tools.web",
                        "return_code": rc,
                        "error_category": "obscura",
                        "outcome": "failure",
                    },
                )
                return ScreenshotPageOutput(url=args.url, error=f"obscura_failed_{rc}")

            # Re-check policy on final redirect destination
            final_verdict, _ = await validate_url(final_url)
            if final_verdict != UrlPolicyVerdict.OK:
                return ScreenshotPageOutput(
                    url=args.url, error=f"redirect_blocked_{final_verdict.value}"
                )

            data = temp_png.read_bytes()
            dimensions = _validate_png(data)

            if not dimensions:
                return ScreenshotPageOutput(url=args.url, error="invalid_png_data")

            width, height = dimensions
            digest = hashlib.sha256(data).hexdigest()
            art_id = str(uuid7())

            # Move validated PNG to content-addressed artifact directory
            artifacts_dir = _get_artifacts_dir()
            final_artifact_path = artifacts_dir / f"{digest}.png"

            if not final_artifact_path.exists():
                shutil.move(str(temp_png), str(final_artifact_path))

            persisted_artifact_id = await _persist_screenshot_artifact(final_artifact_path)

            return ScreenshotPageOutput(
                url=args.url,
                artifact_id=str(persisted_artifact_id or art_id),
                artifact_handle=f"art_{digest[:16]}",
                sha256_digest=digest,
                file_size_bytes=len(data),
                width=width,
                height=height,
                trust=TrustLevel.UNTRUSTED_ARTIFACT,
                provenance=Provenance(
                    producer_type="SERVICE",
                    producer_id="obscura",
                    tool_name="screenshot_page",
                    tool_version="1.0",
                    artifact_sha256=digest,
                    observed_at=datetime.now(UTC),
                ),
            )

        except TimeoutError:
            return ScreenshotPageOutput(url=args.url, error="timeout")
        except Exception as e:
            logger.exception(
                "screenshot_page error",
                extra={
                    "event": "web.screenshot_error",
                    "component": "tools.web",
                    "error_category": type(e).__name__,
                    "outcome": "failure",
                },
            )
            return ScreenshotPageOutput(url=args.url, error=type(e).__name__)


# =================================== WEB SEARCH ==============================================


class WebSearchArgs(BaseModel):
    """Represent WebSearchArgs."""

    query: str = Field(min_length=3, max_length=500)


class SearchResult(BaseModel):
    """Represent SearchResult."""

    title: str
    url: str
    snippet: str
    score: float | None = None
    published_date: datetime | None = None


class WebSearchError(StrEnum):
    """Represent WebSearchError."""

    USAGE_LIMIT_EXCEEDED = "usage_limit_exceeded"
    AUTHENTICATION_FAILED = "authentication_failed"
    ACCESS_DENIED = "access_denied"
    BAD_REQUEST = "bad_request"
    INTERNAL_ERROR = "internal_error"
    HTTP_ERROR = "http_error"
    NETWORK_ERROR = "network_error"
    INVALID_RESPONSE = "invalid_response"


class WebSearchOutput(BaseModel):
    """Represent WebSearchOutput."""

    results: list[SearchResult] = Field(default_factory=list)
    trust: TrustLevel = TrustLevel.EXTERNAL_SOURCE
    provenance: Provenance | None = None
    error: WebSearchError | None = None


MAX_SEARCH_RESULTS = 10

tavily_http = httpx.AsyncClient(
    base_url="https://api.tavily.com",
    timeout=httpx.Timeout(12.0, connect=3.0, pool=2.0),
    limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
    follow_redirects=False,
    trust_env=False,
)
tavily_client = AsyncTavilyClient(api_key=settings.tavily_api_key, client=tavily_http)

URL_ADAPTER = TypeAdapter(AnyHttpUrl)


async def web_search(args: WebSearchArgs) -> WebSearchOutput:  # noqa: C901,PLR0912,PLR0915
    """Search on the web to query about a claim."""

    def failure(error: WebSearchError) -> WebSearchOutput:
        return WebSearchOutput(
            error=error,
            provenance=Provenance(
                producer_type="SERVICE",
                producer_id="tavily",
                tool_name="web_search",
                tool_version="1.0",
                observed_at=datetime.now(UTC),
            ),
        )

    try:
        response = await tavily_client.search(
            query=args.query,
            timeout=12.0,
            search_depth="basic",
            topic="general",
            max_results=MAX_SEARCH_RESULTS,
            include_answer=False,
            include_raw_content=False,
            include_images=False,
        )

    except UsageLimitExceededError as e:
        logger.warning(
            "tavily usage limit reached: %s",
            type(e).__name__,
            extra={
                "event": "search.rate_limited",
                "component": "tools.web",
                "error_category": type(e).__name__,
                "outcome": "rate_limited",
            },
        )
        return failure(WebSearchError.USAGE_LIMIT_EXCEEDED)

    except (InvalidAPIKeyError, MissingAPIKeyError) as e:
        logger.error(
            "Tavily authentication failed",
            extra={
                "event": "search.authentication_failed",
                "component": "tools.web",
                "error_category": type(e).__name__,
                "outcome": "failure",
            },
        )
        return failure(WebSearchError.AUTHENTICATION_FAILED)

    except ForbiddenError:
        logger.error(
            "Tavily rejected request",
            extra={
                "event": "search.request_rejected",
                "component": "tools.web",
                "outcome": "failure",
            },
        )
        return failure(WebSearchError.ACCESS_DENIED)

    except BadRequestError:
        logger.exception(
            "Tavily rejected search parameters",
            extra={
                "event": "search.parameters_rejected",
                "component": "tools.web",
                "outcome": "failure",
            },
        )
        return failure(WebSearchError.BAD_REQUEST)

    except httpx.RequestError as e:
        logger.warning(
            "Tavily network error",
            extra={
                "event": "search.network_error",
                "component": "tools.web",
                "error_category": type(e).__name__,
                "outcome": "failure",
            },
        )
        return failure(WebSearchError.NETWORK_ERROR)

    except httpx.HTTPStatusError as e:
        logger.error(
            "tavily HTTP failure: status=%s",
            e.response.status_code,
            extra={
                "event": "search.http_error",
                "component": "tools.web",
                "status_code": e.response.status_code,
                "outcome": "failure",
            },
        )
        return failure(WebSearchError.HTTP_ERROR)

    except Exception as e:
        logger.exception(
            "Unexpected Tavily failure",
            extra={
                "event": "search.unexpected_error",
                "component": "tools.web",
                "error_category": type(e).__name__,
                "outcome": "failure",
            },
        )
        return failure(WebSearchError.INTERNAL_ERROR)

    raw_results = response["results"]
    results = []
    rejected_results = 0

    for item in raw_results[:MAX_SEARCH_RESULTS]:
        if not isinstance(item, dict):
            rejected_results += 1
            continue

        raw_url = item.get("url")

        try:
            parsed_url = URL_ADAPTER.validate_python(raw_url)

            if parsed_url.scheme not in ("http", "https"):
                rejected_results += 1
                continue

            url_parts = urlsplit(str(parsed_url))

            if (
                not url_parts.hostname
                or url_parts.username is not None
                or url_parts.password is not None
            ):
                rejected_results += 1
                continue

            validated_url = str(parsed_url)

        except (ValidationError, TypeError, ValueError):
            rejected_results += 1
            continue

        title = item.get("title")
        snippet = item.get("content")

        title = title[:300] if isinstance(title, str) else ""
        snippet = snippet[:2000] if isinstance(snippet, str) else ""

        if not title and not snippet:
            rejected_results += 1
            continue

        try:
            results.append(
                SearchResult(
                    title=title,
                    url=validated_url,
                    snippet=snippet,
                    score=item.get("score"),
                    published_date=item.get("published_date"),
                )
            )

        except ValidationError:
            rejected_results += 1
            continue

    return WebSearchOutput(
        results=results,
        provenance=Provenance(
            producer_type="SERVICE",
            producer_id="tavily",
            tool_name="web_search",
            tool_version="1.0",
            observed_at=datetime.now(UTC),
        ),
    )
