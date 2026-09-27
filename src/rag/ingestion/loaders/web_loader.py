# /src/rag/ingestion/loaders/web_loader.py

import asyncio
import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import lxml.html
import trafilatura

from rag.ingestion.loaders import markdown
from rag.ingestion.loaders.base import FetcherProtocol, LoaderProtocol
from rag.schemas import (
    FetchedPage,
    LoadedDocument,
    LoaderError,
    SourceMetadata,
    WebFetchConfig,
    WebLoaderMethod,
)

ALLOWED_SCHEMES = frozenset({"http", "https"})

HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
TEXT_CONTENT_TYPES = frozenset({"text/plain", "text/markdown", "text/x-markdown"})

JINA_BASE_URL = "https://r.jina.ai/"

HTML_SUFFIXES = (".html", ".htm", ".xhtml")

INLINE_TAG_RE = re.compile(
    r"</?(?:sup|sub|b|i|em|strong|u|s|small|span|br|abbr|cite|mark|q)(?:\s[^<>]*)?/?>",
    re.IGNORECASE,
)


class WebLoader(LoaderProtocol, FetcherProtocol):
    """Implements both protocols for `source_type="web"`: it fetches, then it parses."""

    def __init__(
        self,
        config: WebFetchConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config or WebFetchConfig()
        self._transport = transport

    async def fetch(self, url: str, method: WebLoaderMethod | None = None) -> FetchedPage:
        """Retrieve the page. `method` defaults to the configured one."""
        match method or self._config.method:
            case WebLoaderMethod.MANUAL:
                return await self._fetch_manual(url)
            case WebLoaderMethod.JINA:
                return await self._fetch_jina(url)
            case WebLoaderMethod.CRAWL4AI:
                return await self._fetch_crawl4ai(url)
            case unknown:  # pragma: no cover - unreachable while the enum is closed
                raise LoaderError(f"Unknown fetch method: {unknown}")

    async def _fetch_manual(self, url: str) -> FetchedPage:
        """httpx GET, following redirects by hand."""
        config = self._config
        current = url

        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            timeout=config.timeout_seconds,
            headers={
                "User-Agent": config.user_agent,
                "Accept-Encoding": "gzip, deflate",
            },
        ) as client:
            for _ in range(config.max_redirects + 1):
                await _assert_fetchable(current)
                response = await _send(client, current)
                try:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise LoaderError(f"{current}: {response.status_code} with no Location")
                        current = str(response.url.join(location))
                        continue
                    _assert_readable(response, current)
                    content = await _read_capped(response, config.max_size_bytes, current)
                finally:
                    await response.aclose()

                return FetchedPage(
                    url=current,
                    content=content,
                    content_type=_normalized_content_type(response),
                    method=WebLoaderMethod.MANUAL,
                )

        raise LoaderError(f"{url}: more than {config.max_redirects} redirects")

    async def _fetch_jina(self, url: str) -> FetchedPage:
        """`https://r.jina.ai/{url}` → Markdown."""
        config = self._config
        await _assert_fetchable(url)

        headers = {
            "User-Agent": config.user_agent,
            "Accept": "text/plain",
            "X-Return-Format": "markdown",
        }
        if config.jina_api_key:
            headers["Authorization"] = f"Bearer {config.jina_api_key}"

        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=True,
            max_redirects=config.max_redirects,
            timeout=config.timeout_seconds,
            headers=headers,
        ) as client:
            response = await _send(client, f"{JINA_BASE_URL}{url}")
            try:
                _assert_readable(response, url)
                content = await _read_capped(response, config.max_size_bytes, url)
            finally:
                await response.aclose()

        return FetchedPage(
            url=url,
            content=content,
            content_type="text/markdown",
            method=WebLoaderMethod.JINA,
        )

    async def _fetch_crawl4ai(self, url: str) -> FetchedPage:
        """Headless Chromium renders the page; the archive is its pruned Markdown."""
        config = self._config
        await _assert_fetchable(url)

        try:
            from crawl4ai import (
                AsyncWebCrawler,
                CrawlerRunConfig,
                DefaultMarkdownGenerator,
                PruningContentFilter,
            )
        except ImportError as exc:
            raise LoaderError(
                "fetch method 'crawl4ai' requires the crawl4ai package, which is not installed"
            ) from exc

        run_config = CrawlerRunConfig(
            page_timeout=int(config.timeout_seconds * 1000),
            markdown_generator=DefaultMarkdownGenerator(
                content_filter=PruningContentFilter(preserve_tags=HEADING_TAGS),
                options={"ignore_links": True},
            ),
        )

        try:
            async with AsyncWebCrawler() as crawler:
                result = await crawler.arun(url=url, config=run_config)
        except Exception as exc:
            raise LoaderError(f"Cannot render {url}: {exc}") from exc

        if not getattr(result, "success", False):
            reason = getattr(result, "error_message", None) or "unknown error"
            raise LoaderError(f"Cannot render {url}: {reason}")

        final_url = str(getattr(result, "url", "") or url)
        await _assert_fetchable(final_url)

        content = _crawl4ai_markdown(result.markdown).encode("utf-8")
        if not content.strip():
            raise LoaderError(f"{url}: rendered page produced no text")
        if len(content) > config.max_size_bytes:
            raise LoaderError(f"{url}: rendered page exceeds {config.max_size_mb} MB")

        return FetchedPage(
            url=final_url,
            content=content,
            content_type="text/markdown",
            method=WebLoaderMethod.CRAWL4AI,
        )

    @staticmethod
    def title_of(page: FetchedPage) -> str | None:
        """What the fetched page calls itself, or None — for naming the source."""
        if page.suffix == ".html":
            return _html_title(page.content)
        text = page.content.decode("utf-8", errors="replace")
        return markdown.first_heading(markdown.to_blocks(text))

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        """Parse the ARCHIVED page. LoaderProtocol's signature, unchanged."""
        try:
            raw = file_path.read_bytes()
        except OSError as exc:
            raise LoaderError(f"Cannot read archived page {metadata.filename}: {exc}") from exc

        if not raw.strip():
            raise LoaderError(f"Archived page {metadata.filename} is empty")

        if _is_html(file_path):
            text, title = _extract_html(raw, metadata.url)
        else:
            text, title = raw.decode("utf-8", errors="replace"), None

        blocks = markdown.to_blocks(text)
        if not blocks:
            raise LoaderError(
                f"No text could be extracted from {metadata.filename} "
                "(a JavaScript-rendered page needs fetch method 'crawl4ai' or 'jina')"
            )

        return LoadedDocument(
            source_id=metadata.source_id,
            blocks=blocks,
            title=title or markdown.first_heading(blocks) or metadata.filename,
            page_count=None,
            url=metadata.url,
            warnings=[],
        )


def _is_html(file_path: Path) -> bool:
    """Whether the archive holds HTML, decided by the leaf name the worker chose."""
    return file_path.suffix.lower() in HTML_SUFFIXES


HEADING_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6"]
FIRST_H1_RE = re.compile(r"^# .+$", re.MULTILINE)


def _crawl4ai_markdown(markdown: object) -> str:
    """The pruned Markdown of a crawl4ai result, or the raw one when pruning ate it all."""
    raw = str(getattr(markdown, "raw_markdown", None) or markdown or "")
    fit = str(getattr(markdown, "fit_markdown", None) or "")
    if not fit.strip():
        return raw

    title = FIRST_H1_RE.search(raw)
    if title and not FIRST_H1_RE.search(fit):
        return f"{title.group(0)}\n\n{fit}"
    return fit


def _extract_html(raw: bytes, url: str | None) -> tuple[str, str | None]:
    """HTML → Markdown via trafilatura, plus the document's own title."""
    try:
        extracted = trafilatura.extract(
            raw,
            url=url,
            output_format="markdown",
            include_tables=True,
            include_comments=False,
            include_links=False,
        )
    except Exception as exc:
        raise LoaderError(f"Cannot parse HTML: {exc}") from exc

    return _strip_inline_tags(extracted or ""), _html_title(raw)


def _strip_inline_tags(text: str) -> str:
    """Drop the inline HTML trafilatura leaves in its Markdown, keeping the words."""
    return INLINE_TAG_RE.sub("", text)


def _html_title(raw: bytes) -> str | None:
    """The page's declared title, or None. Its absence is never a failure."""
    try:
        document = trafilatura.extract_metadata(raw)
    except Exception:
        return None
    title = getattr(document, "title", None)
    if not title:
        return title
    try:
        headings = lxml.html.fromstring(raw).xpath("//h1")
    except Exception:
        return title
    if len(headings) != 1:
        return title
    heading = " ".join(headings[0].text_content().split())
    return heading if heading and title.startswith(heading) else title


async def _send(client: httpx.AsyncClient, url: str) -> httpx.Response:
    """One streamed GET, with httpx's exception family translated at the boundary."""
    try:
        return await client.send(client.build_request("GET", url), stream=True)
    except httpx.HTTPError as exc:
        raise LoaderError(f"Cannot fetch {url}: {exc}") from exc


def _assert_readable(response: httpx.Response, url: str) -> None:
    """A 2xx carrying something this loader can actually parse."""
    if not response.is_success:
        raise LoaderError(f"{url} returned HTTP {response.status_code}")

    content_type = _bare_content_type(response)
    if content_type and content_type not in HTML_CONTENT_TYPES | TEXT_CONTENT_TYPES:
        raise LoaderError(f"{url} returned unsupported content type {content_type}")


async def _read_capped(response: httpx.Response, limit: int, url: str) -> bytes:
    """Stream the body, stopping the moment it exceeds the cap."""
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > limit:
                raise LoaderError(f"{url} exceeds the {limit // (1024 * 1024)} MB fetch limit")
            chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise LoaderError(f"Cannot read {url}: {exc}") from exc
    return b"".join(chunks)


def _bare_content_type(response: httpx.Response) -> str:
    """The media type without parameters: "text/html; charset=utf-8" → "text/html"."""
    return response.headers.get("content-type", "").split(";")[0].strip().lower()


def _normalized_content_type(response: httpx.Response) -> str:
    """Reduce whatever arrived to the two values `FetchedPage` documents."""
    return "text/html" if _bare_content_type(response) in HTML_CONTENT_TYPES else "text/markdown"


async def _assert_fetchable(url: str) -> None:
    """Scheme and destination address, checked before a connection is opened."""
    parts = urlsplit(url)

    if parts.scheme not in ALLOWED_SCHEMES:
        raise LoaderError(f"Unsupported URL scheme {parts.scheme!r}: only http and https")

    host = parts.hostname
    if not host:
        raise LoaderError(f"{url} has no host")

    for address in await _resolve(host):
        if not _is_public(address):
            raise LoaderError(f"{url} resolves to non-public address {address}")


async def _resolve(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Every address the host resolves to, not just the first."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise LoaderError(f"Cannot resolve {host}: {exc}") from exc

    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        literal = info[4][0]
        try:
            addresses.append(ipaddress.ip_address(literal))
        except ValueError:
            raise LoaderError(f"Cannot interpret address for {host}: {literal}") from None
    return addresses


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether an address belongs to the public internet."""
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped

    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )
