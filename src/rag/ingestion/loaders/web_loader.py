# /src/rag/ingestion/loaders/web_loader.py
"""Web page → ContentBlocks, in two halves that are deliberately separate.

`fetch()` retrieves bytes; `load()` parses an archived file. They are split because
the worker writes the bytes to object storage in between (D24): `load()` therefore
always reads a durable file, a re-ingest reproduces the page as it was on the day it
was added rather than substituting whatever the URL serves today, and
`GET /sources/{id}/download` has something to return for a web source at all.

Three fetch methods, one loader (D25)
-------------------------------------
`manual` (httpx), `crawl4ai` (headless browser) and `jina` (third-party reader) differ
only in *how the bytes are obtained*, never in what a loaded document is. A class per
method would triple the URL validation, the address blocklist, the size cap and the
archive contract, and `_select_loader` would have to branch on something that is not
`source_type`. So adding a method is a branch in `fetch()` plus a `WebLoaderMethod`
member — never a new loader class.

`manual` is the default because it is the only one with no browser and no third
party. `crawl4ai` costs a Chromium process per fetch and hands page JavaScript a
renderer inside the worker; `jina` sends the URL *and the page content* to someone
else. Both are real capabilities for JavaScript-only pages and both stay opt-in at the
level of configuration. `crawl4ai` is imported inside its own branch even though the
package is declared: the import pulls in Playwright, and a worker running `manual`
should not pay that at startup — nor fail there when the browser binary has never
been downloaded (`playwright install`), which is a separate step from installing
the package.

Everything converges on Markdown
--------------------------------
`jina` and `crawl4ai` return Markdown; `manual` returns HTML and trafilatura is asked
for Markdown rather than plain text. All three then go through `loaders/markdown.py`,
the same parser the PDF loader uses — which is why a web source gets real
`section_path` values instead of one undifferentiated blob, and why the parse does
not depend on which method produced the archive.

Fetching from inside `rag/`
---------------------------
This is allowed: §3.1 forbids `fastapi` and `sqlalchemy` under `rag/`, not I/O. The
loader still touches no database, no object storage and no request context, and it
reads no settings — `WebFetchConfig` is injected. The rules that govern reading a
page (timeout, redirect policy, size cap, address blocklist, user agent) live beside
the parser that depends on them rather than being reimplemented, slightly
differently, in the worker and again in `eval/`.
"""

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

# What a page may come back as. An `application/pdf` at the end of a URL is not an
# error the user can act on from here — it needs the PDF loader and a different
# source type — so it is refused by name rather than parsed as broken text.
HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
TEXT_CONTENT_TYPES = frozenset({"text/plain", "text/markdown", "text/x-markdown"})

# Trailing slash included: the reader takes the target URL appended whole, as in
# `https://r.jina.ai/https://example.com/page`. Joining with urljoin would eat the
# target's own scheme.
JINA_BASE_URL = "https://r.jina.ai/"

HTML_SUFFIXES = (".html", ".htm", ".xhtml")

# The inline formatting tags trafilatura carries through into its Markdown output.
# A closed list rather than a general tag pattern — see `_strip_inline_tags`.
INLINE_TAG_RE = re.compile(
    r"</?(?:sup|sub|b|i|em|strong|u|s|small|span|br|abbr|cite|mark|q)(?:\s[^<>]*)?/?>",
    re.IGNORECASE,
)


class WebLoader(LoaderProtocol, FetcherProtocol):
    """Implements both protocols for `source_type="web"`: it fetches, then it parses.

    Naming both as bases buys one thing — an unimplemented method fails at
    instantiation rather than at the first call. Nothing depends on the inheritance:
    these are Protocols, so a test double is any object with the right shape.
    """

    def __init__(
        self,
        config: WebFetchConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # Config is defaulted so `eval/` and a CLI backfill can construct one bare;
        # the worker passes the operator's `IngestionSettings` mapped onto a
        # WebFetchConfig.
        self._config = config or WebFetchConfig()
        # None in production — httpx builds its own. A test passes an
        # `httpx.MockTransport` so the redirect, status, content-type and size-cap
        # branches can be exercised without a network, which is the only way those
        # guards get covered at all: they are exactly the paths a live fetch never
        # takes on a good day.
        self._transport = transport

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    async def fetch(self, url: str, method: WebLoaderMethod | None = None) -> FetchedPage:
        """Retrieve the page. `method` defaults to the configured one.

        Async, unlike `load()`. `load()` is CPU-bound parsing and an `async def`
        there would be a lie that still blocks the event loop; a fetch is I/O the
        worker's event loop genuinely wants to yield on, and `crawl4ai`'s crawler is
        async-only — driving it from a sync method would mean `asyncio.run()` inside
        an already-running loop, which raises.

        Raises:
            LoaderError: for a scheme other than http/https; a host resolving to a
                loopback, link-local, private or reserved address; a body over the
                size cap; too many redirects; a non-2xx status; or a content type
                that is neither HTML nor text. Never an HTTP exception — the worker
                maps failures to a source status and cannot be asked to know httpx.
        """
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
        """httpx GET, following redirects by hand.

        By hand because httpx's own `follow_redirects` would resolve and connect to
        each hop before this code ever saw it, and the address blocklist has to run
        on *every* hop: a check that only inspects the submitted URL is worthless
        against a public host that 302s to 127.0.0.1.
        """
        config = self._config
        current = url

        async with httpx.AsyncClient(
            transport=self._transport,
            follow_redirects=False,
            timeout=config.timeout_seconds,
            headers={
                "User-Agent": config.user_agent,
                # Compressed transfer is fine — httpx decodes as it streams, and the
                # size cap below counts decoded bytes, so a compression bomb is
                # capped by what it expands to rather than by what it claimed.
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
                        # Relative Locations are legal and common; resolve against
                        # the hop we are actually on, not the originally submitted URL.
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
        """`https://r.jina.ai/{url}` → Markdown.

        The submitted URL is validated first even though a third party performs the
        actual retrieval: it stops this process being used to ask Jina to read a URL
        it should not, and it keeps the failure identical across methods.

        Redirects are left to httpx here, because every hop is on `r.jina.ai` — a
        host chosen deliberately by the operator who enabled this method, not one an
        attacker supplied.
        """
        config = self._config
        await _assert_fetchable(url)

        headers = {
            "User-Agent": config.user_agent,
            "Accept": "text/plain",
            # Ask for Markdown explicitly rather than taking the default: the heading
            # structure is the whole reason to prefer a reader over scraping.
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
        """Headless Chromium renders the page; the archive is its pruned Markdown.

        crawl4ai does not strip boilerplate unless told to: `str(result.markdown)` is
        `raw_markdown` (0.9.2's `MarkdownGenerationResult.__str__`), nav, footer and
        cookie banner included — and a nav menu is usually a run of `## Item` lines
        that a heading-aware chunker would turn into one junk section each. So a
        `PruningContentFilter` runs and `fit_markdown` is archived; see
        `_crawl4ai_markdown` for the fallback and the measurements behind the
        settings.

        The blocklist is enforced on the submitted URL *and* on the URL the crawler
        reports having ended on. It cannot be enforced per hop: the browser follows
        its own redirects internally and does not offer them for inspection. Stated
        plainly because it is a real gap — a page that redirects through a private
        address is still *requested* by the browser; what this prevents is the
        response being archived and ingested. That, plus the renderer's own attack
        surface, is why the method is opt-in.
        """
        config = self._config
        await _assert_fetchable(url)

        try:
            # Lazy: a worker configured for `manual` must not need Chromium in its
            # image, and importing this at module scope would put it there.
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
                # Default threshold (0.48, "fixed"): 0.35 and "dynamic" were measured
                # too and kept exactly the same headings on every test page.
                # `preserve_tags` keeps a heading the length score would prune — a
                # heading is short text by nature, which is what the score punishes.
                content_filter=PruningContentFilter(preserve_tags=HEADING_TAGS),
                # Links dropped for the same reason `_extract_html` drops them, and
                # because a linked heading ("## [Coroutines](https://…)") would
                # otherwise put a URL into every section_path under it.
                options={"ignore_links": True},
            ),
        )

        try:
            async with AsyncWebCrawler() as crawler:
                result = await crawler.arun(url=url, config=run_config)
        except Exception as exc:  # the crawler raises browser errors, not one base type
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

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    @staticmethod
    def title_of(page: FetchedPage) -> str | None:
        """What the fetched page calls itself, or None — for naming the source.

        Separate from `load()` because the worker needs it at archive time, beside
        the other facts about the fetch, while `load()` runs later inside
        `IngestionService` and hands back chunks, not the document. The same two
        sources `load()` titles a document from, minus its last resort (the URL):
        None is what tells the caller to keep showing the link.
        """
        if page.suffix == ".html":
            return _html_title(page.content)
        text = page.content.decode("utf-8", errors="replace")
        return markdown.first_heading(markdown.to_blocks(text))

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        """Parse the ARCHIVED page. LoaderProtocol's signature, unchanged.

        Branches on what is in the file, not on how it got there: HTML goes through
        trafilatura, Markdown is parsed directly, because a reader that already
        produced `## Heading` has done the work trafilatura would be guessing at.
        """
        try:
            raw = file_path.read_bytes()
        except OSError as exc:
            raise LoaderError(f"Cannot read archived page {metadata.filename}: {exc}") from exc

        if not raw.strip():
            raise LoaderError(f"Archived page {metadata.filename} is empty")

        if _is_html(file_path):
            text, title = _extract_html(raw, metadata.url)
        else:
            # Bytes this loader wrote itself from a reader's UTF-8 output; `replace`
            # is belt-and-braces for an archive that predates that guarantee.
            text, title = raw.decode("utf-8", errors="replace"), None

        blocks = markdown.to_blocks(text)
        if not blocks:
            # A page that fetched successfully and extracted to nothing is the
            # JavaScript-only case: the shell arrived, the content never did.
            # Failing names it, where zero chunks would leave the user to guess.
            raise LoaderError(
                f"No text could be extracted from {metadata.filename} "
                "(a JavaScript-rendered page needs fetch method 'crawl4ai' or 'jina')"
            )

        return LoadedDocument(
            source_id=metadata.source_id,
            blocks=blocks,
            # What the page says it is called (trafilatura prefers the article's
            # <h1> to a <title> carrying a " | Site Name" suffix), then the first
            # heading, then the URL that `filename` holds for a web source.
            title=title or markdown.first_heading(blocks) or metadata.filename,
            # No pages: a web page is one continuous document, and section_path is
            # what a citation points at instead.
            page_count=None,
            # The URL actually read (after redirects) — threaded from metadata.url
            # rather than re-derived, since it is already computed by fetch() and a
            # web chunk's `url` has nothing correct to be set to without it.
            url=metadata.url,
            warnings=[],
        )


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def _is_html(file_path: Path) -> bool:
    """Whether the archive holds HTML, decided by the leaf name the worker chose.

    `FetchedPage.suffix` picks that name, so the two ends of the archive agree by
    construction. `file_path` is authoritative here — unlike in the text loader,
    where the archive keeps the user's filename: `metadata.filename` holds the source
    URL for a web source, and a URL path may end in anything at all.
    """
    return file_path.suffix.lower() in HTML_SUFFIXES


# Every heading level, for `PruningContentFilter(preserve_tags=...)`.
HEADING_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6"]
FIRST_H1_RE = re.compile(r"^# .+$", re.MULTILINE)


def _crawl4ai_markdown(markdown: object) -> str:
    """The pruned Markdown of a crawl4ai result, or the raw one when pruning ate it all.

    Measured with exactly these settings (raw → archived headings, H1 restored):
    Wikipedia's RAG article 15 → 14, docs.python.org asyncio-task 51 → 47 (only
    repeats of its nav headings), FastAPI's dependencies tutorial 14 → 14,
    martinfowler.com/microservices 37 → 17. Headings were counted, not characters,
    because a heading is what `section_path` is built from. What went was mostly the
    intended target — "Contents", "Topics", "about me", "follow" — with two costs:

    - Fowler's sidebars (eight `###` asides inside the article) are pruned with
      their container; `preserve_tags` cannot keep a heading whose parent is gone.
    - Wikipedia's `<h1>` went too, which is why the raw page's first H1 is put back
      when the fit version lost it: `load()` falls back to the first heading for the
      title, and without the H1 the article would be named after its first section
      and every `section_path` would lack its root.

    Sphinx's "Navigation" / "Table of Contents" survive every threshold tried; that
    residue is accepted rather than tuned for per site.

    `fit_markdown` is empty when no filter ran or the filter removed everything
    (a page whose text is all short fragments); raw is then better than a failed
    ingest. A plain string is accepted too — what older crawl4ai returned.
    """
    raw = str(getattr(markdown, "raw_markdown", None) or markdown or "")
    fit = str(getattr(markdown, "fit_markdown", None) or "")
    if not fit.strip():
        return raw

    title = FIRST_H1_RE.search(raw)
    if title and not FIRST_H1_RE.search(fit):
        return f"{title.group(0)}\n\n{fit}"
    return fit


def _extract_html(raw: bytes, url: str | None) -> tuple[str, str | None]:
    """HTML → Markdown via trafilatura, plus the document's own title.

    Bytes rather than a decoded string: trafilatura reads the charset from the
    `<meta>` declaration, which a caller who had already guessed UTF-8 would have
    destroyed.

    `favor_precision` is deliberately NOT set, which is the opposite of the obvious
    choice and was settled by measurement (`scripts/test/web_extractor.py`):

    | page                    | precision  | default     |
    |-------------------------|------------|-------------|
    | Wikipedia, RAG article  | 0 headings | 14 headings |
    | docs.python.org asyncio | 2 headings | 17 headings |

    Precision mode prunes the heading elements themselves, and it buys 2-4% fewer
    characters for it. Trading every heading in the document for a rounding error in
    boilerplate is a bad deal here specifically because `section_path` is built from
    those headings — it is the difference between a citation that says *where* in the
    page an answer was and one that says only *that* it was on the page.

    Links are still dropped: a URL embedded in prose embeds as noise, and unlike a
    heading it carries no structure the chunker can use.
    """
    try:
        extracted = trafilatura.extract(
            raw,
            url=url,
            output_format="markdown",
            include_tables=True,
            include_comments=False,
            include_links=False,
        )
    except Exception as exc:  # lxml raises parser errors of several types
        raise LoaderError(f"Cannot parse HTML: {exc}") from exc

    return _strip_inline_tags(extracted or ""), _html_title(raw)


def _strip_inline_tags(text: str) -> str:
    """Drop the inline HTML trafilatura leaves in its Markdown, keeping the words.

    Wikipedia alone puts 80 `<sup>` footnote markers into a single article, and raw
    tags reach the embedder as tokens that mean nothing. Only this closed list is
    touched, never a generic `<[a-z]+>`: docs.python.org emits the literal text
    `<coroutine>`, and a blanket strip would silently delete content on exactly the
    technical pages this system is most often pointed at.

    Tags go, their contents stay. `<sup>[4]</sup>` becoming `[4]` is what a plain
    reading of the page looks like anyway, whereas dropping the element would turn
    `x<sup>2</sup>` into `x` and quietly corrupt every exponent on the page.
    """
    return INLINE_TAG_RE.sub("", text)


def _html_title(raw: bytes) -> str | None:
    """The page's declared title, or None. Its absence is never a failure.

    trafilatura often hands back the `<title>` whole, site suffix included —
    Wikipedia's "Tên lửa – Wikipedia tiếng Việt", whose `sitename` ("Quỹ Wikimedia")
    matches no part of it, so stripping by sitename cannot work. The page's own
    single `<h1>` can: when the title *starts with* it, the rest is the suffix.
    Only then — an h1 that is not a prefix may be a section heading or a logo, and
    guessing wrong renames the source to something the page never called itself.
    """
    try:
        document = trafilatura.extract_metadata(raw)
    except Exception:
        return None
    title = getattr(document, "title", None)
    if not title:
        return title
    try:
        headings = lxml.html.fromstring(raw).xpath("//h1")
    except Exception:  # an unparseable page still has the title trafilatura found
        return title
    if len(headings) != 1:
        return title
    heading = " ".join(headings[0].text_content().split())
    return heading if heading and title.startswith(heading) else title


# ---------------------------------------------------------------------------
# Guards (D25) — every method, not just `manual`
# ---------------------------------------------------------------------------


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
    """Stream the body, stopping the moment it exceeds the cap.

    Enforced while streaming rather than from `Content-Length`, which is a claim: a
    header can say 1 KB while the socket keeps producing bytes until the worker's
    memory is gone. Reading incrementally also means an oversized page costs one
    buffer of wasted bandwidth instead of all of it.
    """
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
    """Reduce whatever arrived to the two values `FetchedPage` documents.

    `text/plain` becomes `text/markdown` rather than a third case: an archive of
    plain text parses correctly through the Markdown path (a file with no `#` and no
    pipes is a run of paragraphs), and a third value would mean a third branch in
    `load()` and a third archive suffix for no difference in behaviour.
    """
    return "text/html" if _bare_content_type(response) in HTML_CONTENT_TYPES else "text/markdown"


async def _assert_fetchable(url: str) -> None:
    """Scheme and destination address, checked before a connection is opened.

    Re-run on every redirect hop by `_fetch_manual`. The residual risk is DNS
    rebinding: httpx resolves the name again when it connects, and a record with a
    one-second TTL can answer differently the second time. Closing that needs the
    connection pinned to the address checked here, which httpx does not expose. It
    is recorded rather than pretended away, and it is a far narrower hole than the
    redirect one this does close.
    """
    parts = urlsplit(url)

    if parts.scheme not in ALLOWED_SCHEMES:
        # `file://` would read the worker's own disk and `gopher://` is an SSRF classic.
        raise LoaderError(f"Unsupported URL scheme {parts.scheme!r}: only http and https")

    host = parts.hostname
    if not host:
        raise LoaderError(f"{url} has no host")

    for address in await _resolve(host):
        if not _is_public(address):
            raise LoaderError(f"{url} resolves to non-public address {address}")


async def _resolve(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Every address the host resolves to, not just the first.

    All of them, because the connection may use any: a name answering with one
    public and one loopback address would otherwise pass the check and then connect
    to the loopback. `loop.getaddrinfo` rather than `socket.getaddrinfo` so a slow
    resolver does not block the worker's event loop.
    """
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
            # A scoped IPv6 literal ("fe80::1%eth0") — not a public destination in
            # any case, and an address this code cannot reason about is refused
            # rather than waved through.
            raise LoaderError(f"Cannot interpret address for {host}: {literal}") from None
    return addresses


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether an address belongs to the public internet.

    Each category is named rather than relying on `is_private` alone, which is
    defined per-version by a table of registries and has gained entries between
    Python releases. IPv4-mapped IPv6 is unwrapped first: `::ffff:169.254.169.254`
    is the cloud metadata endpoint wearing a different hat, and seeing through that
    wrapper is exactly what a blocklist is for.
    """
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
