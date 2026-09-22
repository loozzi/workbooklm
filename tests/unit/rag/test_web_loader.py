# /tests/unit/rag/test_web_loader.py
"""The fetch guards are the point of this file.

They are the branches a live fetch never takes on a good day — a redirect into a
private address, a body that keeps coming, a content type nobody can parse — so an
`httpx.MockTransport` is the only thing that exercises them at all. DNS is stubbed
for the same reason: a test that resolves a real name is a test that fails on a
train.
"""

import ipaddress
import sys
import types
import uuid

import httpx
import pytest

from rag.ingestion.loaders import web_loader
from rag.ingestion.loaders.web_loader import WebLoader
from rag.schemas import (
    BlockType,
    FetchedPage,
    LoaderError,
    SourceMetadata,
    WebFetchConfig,
    WebLoaderMethod,
)

PAGE = b"""<html><head><title>The Page</title></head><body><article>
<h1>Intro</h1>
<p>Hello world, this is a reasonably long paragraph of body text used to keep the
extractor from discarding the article as boilerplate.</p>
<h2>Details</h2>
<p>A second paragraph, also long enough that precision-favouring extraction keeps
it rather than pruning it away as page furniture.</p>
</article></body></html>"""


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    """Every hostname resolves to one public address unless a test says otherwise."""
    async def _resolve(host: str):
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(web_loader, "_resolve", _resolve)


def metadata(filename: str = "https://example.com/page") -> SourceMetadata:
    return SourceMetadata(
        source_id=uuid.uuid4(),
        source_type="web",
        filename=filename,
        url=filename,
    )


def loader(handler, **config) -> WebLoader:
    return WebLoader(WebFetchConfig(**config), transport=httpx.MockTransport(handler))


# ---------------------------------------------------------------------------
# fetch — manual
# ---------------------------------------------------------------------------


async def test_manual_fetch_returns_the_bytes_unmodified_for_archiving():
    page = await loader(
        lambda request: httpx.Response(200, content=PAGE, headers={"content-type": "text/html"})
    ).fetch("https://example.com/page")

    assert page.content == PAGE
    assert page.content_type == "text/html"
    assert page.method is WebLoaderMethod.MANUAL
    assert page.suffix == ".html"


async def test_manual_fetch_records_the_url_it_ended_on_not_the_one_submitted():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/final"})
        return httpx.Response(200, content=PAGE, headers={"content-type": "text/html"})

    page = await loader(handler).fetch("https://example.com/start")

    assert page.url == "https://example.com/final"


async def test_the_address_blocklist_is_rechecked_on_every_redirect_hop(monkeypatch):
    """A public host that 302s to loopback is the case a submit-time check misses."""
    async def _resolve(host: str):
        return [ipaddress.ip_address("127.0.0.1" if host == "internal" else "93.184.216.34")]

    monkeypatch.setattr(web_loader, "_resolve", _resolve)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://internal/admin"})

    with pytest.raises(LoaderError, match="non-public address 127.0.0.1"):
        await loader(handler).fetch("https://example.com/page")


async def test_a_redirect_loop_stops_at_the_configured_cap():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/next"})

    with pytest.raises(LoaderError, match="more than 2 redirects"):
        await loader(handler, max_redirects=2).fetch("https://example.com/page")


async def test_a_non_2xx_status_is_a_loader_error_not_an_http_exception():
    with pytest.raises(LoaderError, match="HTTP 404"):
        await loader(lambda request: httpx.Response(404)).fetch("https://example.com/page")


async def test_a_content_type_nobody_can_parse_is_refused_by_name():
    with pytest.raises(LoaderError, match="unsupported content type application/pdf"):
        await loader(
            lambda request: httpx.Response(
                200, content=b"%PDF-1.7", headers={"content-type": "application/pdf"}
            )
        ).fetch("https://example.com/paper")


async def test_the_size_cap_counts_bytes_off_the_socket_not_content_length():
    def handler(request: httpx.Request) -> httpx.Response:
        # A truthful Content-Length would be caught by a header check too; the point
        # is that this one lies and the cap holds anyway.
        return httpx.Response(
            200,
            content=b"x" * (2 * 1024 * 1024),
            headers={"content-type": "text/html", "content-length": "10"},
        )

    with pytest.raises(LoaderError, match="fetch limit"):
        await loader(handler, max_size_mb=1).fetch("https://example.com/big")


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "gopher://example.com/1", "ftp://example.com/x"],
)
async def test_only_http_and_https_are_fetchable(url):
    with pytest.raises(LoaderError, match="Unsupported URL scheme"):
        await loader(lambda request: httpx.Response(200)).fetch(url)


async def test_a_host_resolving_to_a_private_address_is_refused(monkeypatch):
    async def _resolve(host: str):
        # One public and one private answer: the connection may use either, so
        # every address has to pass, not just the first.
        return [ipaddress.ip_address("93.184.216.34"), ipaddress.ip_address("10.0.0.5")]

    monkeypatch.setattr(web_loader, "_resolve", _resolve)

    with pytest.raises(LoaderError, match="non-public address 10.0.0.5"):
        await loader(lambda request: httpx.Response(200)).fetch("https://example.com/page")


# ---------------------------------------------------------------------------
# fetch — jina
# ---------------------------------------------------------------------------


async def test_the_jina_url_appends_the_target_whole():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            200, content=b"# Intro\n\nBody.", headers={"content-type": "text/plain"}
        )

    page = await loader(handler).fetch(
        "https://example.com/page", method=WebLoaderMethod.JINA
    )

    assert seen == ["https://r.jina.ai/https://example.com/page"]
    assert page.method is WebLoaderMethod.JINA
    assert page.content_type == "text/markdown"
    assert page.suffix == ".md"
    # The recorded URL is the page's, not the reader's.
    assert page.url == "https://example.com/page"


async def test_the_jina_key_is_sent_only_when_configured():
    seen: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, content=b"# x", headers={"content-type": "text/plain"})

    await loader(handler).fetch("https://example.com/p", method=WebLoaderMethod.JINA)
    assert "authorization" not in seen[-1]

    await loader(handler, jina_api_key="k").fetch(
        "https://example.com/p", method=WebLoaderMethod.JINA
    )
    assert seen[-1]["authorization"] == "Bearer k"
    assert seen[-1]["x-return-format"] == "markdown"


async def test_the_configured_method_is_the_default():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "r.jina.ai"
        return httpx.Response(200, content=b"# x", headers={"content-type": "text/plain"})

    page = await loader(handler, method=WebLoaderMethod.JINA).fetch("https://example.com/p")

    assert page.method is WebLoaderMethod.JINA


async def test_crawl4ai_says_so_when_the_package_cannot_be_imported(monkeypatch):
    """A None entry in sys.modules makes the import fail the way a missing package does.

    Faked rather than relying on crawl4ai being absent: whether it is installed is a
    property of the machine, and a test that asserts one is a test that flips when
    someone adds the dependency — which is exactly what happened to this one.
    """
    monkeypatch.setitem(sys.modules, "crawl4ai", None)

    with pytest.raises(LoaderError, match="crawl4ai package"):
        await loader(lambda request: httpx.Response(200)).fetch(
            "https://example.com/p", method=WebLoaderMethod.CRAWL4AI
        )


def fake_crawl4ai(monkeypatch, markdown) -> dict:
    """Install a stand-in `crawl4ai` module; returns what `arun` was called with.

    Only the four names `_fetch_crawl4ai` imports. The config objects just record
    their arguments, so a test can assert the filter was actually configured —
    which is the whole fix, and the part a run against real Chromium would not
    isolate.
    """
    seen: dict = {}

    class Recorder:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs

    class Crawler:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def arun(self, url, config):
            seen["url"], seen["config"] = url, config
            return types.SimpleNamespace(success=True, url=url, markdown=markdown)

    module = types.ModuleType("crawl4ai")
    module.AsyncWebCrawler = Crawler
    module.CrawlerRunConfig = Recorder
    module.DefaultMarkdownGenerator = Recorder
    module.PruningContentFilter = Recorder
    monkeypatch.setitem(sys.modules, "crawl4ai", module)
    return seen


def markdown_result(raw: str, fit: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(raw_markdown=raw, fit_markdown=fit)


async def test_crawl4ai_archives_the_pruned_markdown_not_the_raw_page(monkeypatch):
    raw = "## Home\n\n## Blog\n\n# Article\n\nBody.\n\nCookie banner."
    seen = fake_crawl4ai(monkeypatch, markdown_result(raw, "# Article\n\nBody."))

    page = await loader(lambda request: httpx.Response(200)).fetch(
        "https://example.com/p", method=WebLoaderMethod.CRAWL4AI
    )

    assert page.content == b"# Article\n\nBody."
    generator = seen["config"].kwargs["markdown_generator"]
    content_filter = generator.kwargs["content_filter"]
    assert content_filter.kwargs["preserve_tags"] == web_loader.HEADING_TAGS
    assert generator.kwargs["options"] == {"ignore_links": True}


def test_raw_markdown_is_the_fallback_when_pruning_removed_everything():
    assert web_loader._crawl4ai_markdown(markdown_result("# A\n\nBody.", "  ")) == "# A\n\nBody."


def test_the_pages_h1_is_restored_when_pruning_dropped_it():
    """Wikipedia's <h1> is pruned; without it the title becomes the first section."""
    result = markdown_result("# Title\n\n## Contents\n\n## Part\n\nBody.", "## Part\n\nBody.")

    assert web_loader._crawl4ai_markdown(result) == "# Title\n\n## Part\n\nBody."


def test_a_plain_string_markdown_is_accepted_as_it_was_from_older_crawl4ai():
    assert web_loader._crawl4ai_markdown("# A\n\nBody.") == "# A\n\nBody."


# ---------------------------------------------------------------------------
# load — the archived file
# ---------------------------------------------------------------------------


def test_an_html_archive_keeps_the_pages_heading_structure(tmp_path):
    path = tmp_path / "source.html"
    path.write_bytes(PAGE)

    document = WebLoader().load(path, metadata())

    # trafilatura's metadata pass prefers the article's own <h1> to <title>, which
    # on most sites carries a " | Site Name" suffix that is not the document's name.
    assert document.title == "Intro"
    assert document.page_count is None
    body = next(b for b in document.blocks if b.text.startswith("A second paragraph"))
    assert body.section_path == ["Intro", "Details"]
    assert any(b.block_type is BlockType.HEADING for b in document.blocks)


def test_a_loaded_document_carries_the_url_it_was_actually_read_from(tmp_path):
    """Without this, a web chunk's `url` has nothing correct to be set to."""
    path = tmp_path / "source.html"
    path.write_bytes(PAGE)

    document = WebLoader().load(path, metadata("https://example.com/final"))

    assert document.url == "https://example.com/final"


def test_a_markdown_archive_is_parsed_directly(tmp_path):
    """A reader that already produced `## Heading` did the work trafilatura guesses at."""
    path = tmp_path / "source.md"
    path.write_text("# Intro\n\nBody text here.\n\n## Details\n\nMore body text.")

    document = WebLoader().load(path, metadata())

    assert document.title == "Intro"
    assert next(b for b in document.blocks if b.text == "More body text.").section_path == [
        "Intro",
        "Details",
    ]


def test_a_javascript_shell_fails_with_an_actionable_message(tmp_path):
    path = tmp_path / "source.html"
    path.write_bytes(b"<html><body><div id='root'></div></body></html>")

    with pytest.raises(LoaderError, match="crawl4ai"):
        WebLoader().load(path, metadata())


def test_an_empty_archive_fails_rather_than_producing_zero_blocks(tmp_path):
    path = tmp_path / "source.html"
    path.write_bytes(b"")

    with pytest.raises(LoaderError, match="empty"):
        WebLoader().load(path, metadata())


def test_a_missing_archive_raises_loader_error_not_oserror(tmp_path):
    with pytest.raises(LoaderError, match="Cannot read"):
        WebLoader().load(tmp_path / "gone.html", metadata())


# ---------------------------------------------------------------------------
# the blocklist itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "192.168.1.1",
        "172.16.0.1",
        "169.254.169.254",  # the cloud metadata endpoint
        "0.0.0.0",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:169.254.169.254",  # the same metadata endpoint, wrapped
    ],
)
def test_non_public_addresses_are_rejected(address):
    assert not web_loader._is_public(ipaddress.ip_address(address))


@pytest.mark.parametrize(
    "address", ["93.184.216.34", "8.8.8.8", "2606:2800:220:1:248:1893:25c8:1946"]
)
def test_public_addresses_are_allowed(address):
    assert web_loader._is_public(ipaddress.ip_address(address))


# ---------------------------------------------------------------------------
# extraction quality
# ---------------------------------------------------------------------------


def test_html_headings_survive_extraction(tmp_path):
    """`favor_precision` prunes heading elements; a real page loses all of them."""
    path = tmp_path / "source.html"
    path.write_bytes(PAGE)

    document = WebLoader().load(path, metadata())

    headings = [b.text for b in document.blocks if b.block_type is BlockType.HEADING]
    assert headings == ["Intro", "Details"]


def test_inline_html_does_not_reach_the_embedder(tmp_path):
    path = tmp_path / "source.html"
    path.write_bytes(
        b"""<html><body><article><h1>Notes</h1>
        <p>A paragraph long enough to survive extraction, carrying a footnote
        marker<sup>[4]</sup> and some <strong>bold</strong> words in the middle.</p>
        </article></body></html>"""
    )

    document = WebLoader().load(path, metadata())

    body = next(b for b in document.blocks if "footnote" in b.text)
    assert "<sup>" not in body.text and "<strong>" not in body.text
    # The words stay: dropping the element would corrupt `x<sup>2</sup>`.
    assert "[4]" in body.text and "bold" in body.text


def test_angle_bracket_text_that_is_not_a_tag_is_left_alone(tmp_path):
    """docs.python.org emits a literal `<coroutine>`; a blanket strip would eat it."""
    path = tmp_path / "source.html"
    path.write_bytes(
        b"""<html><body><article><h1>API</h1>
        <p>Calling the function returns a &lt;coroutine&gt; object that must be
        awaited before the result becomes available to the caller of the API.</p>
        </article></body></html>"""
    )

    document = WebLoader().load(path, metadata())

    assert any("<coroutine>" in b.text for b in document.blocks)


# ---------------------------------------------------------------------------
# title_of — what the worker names the source by
# ---------------------------------------------------------------------------


def fetched(content: bytes, content_type: str) -> FetchedPage:
    return FetchedPage(
        url="https://example.com/page",
        content=content,
        content_type=content_type,
        method=WebLoaderMethod.MANUAL,
    )


def test_an_html_page_is_titled_by_its_heading_not_the_site_suffixed_title_tag():
    page = (
        PAGE.decode()
        .replace("<title>The Page</title>", "<title>Tên lửa – Wikipedia tiếng Việt</title>")
        .replace("<h1>Intro</h1>", "<h1>Tên lửa</h1>")
        .encode()
    )

    assert WebLoader.title_of(fetched(page, "text/html")) == "Tên lửa"


def test_a_markdown_archive_is_titled_by_its_first_heading():
    page = fetched("# Tên lửa\n\nMột đoạn văn.\n".encode(), "text/markdown")

    assert WebLoader.title_of(page) == "Tên lửa"


def test_a_page_with_no_title_gives_none_so_the_url_stays_the_name():
    # None rather than the URL: falling back is the caller's decision, and the UI
    # already shows host + path for a web source with no title.
    assert WebLoader.title_of(fetched(b"just some words, no heading", "text/markdown")) is None


def test_an_h1_that_is_not_a_prefix_of_the_title_does_not_replace_it(monkeypatch):
    # Pinned, because trafilatura sometimes picks the h1 itself: what is under test is
    # the prefix rule, applied to whatever title trafilatura hands back.
    monkeypatch.setattr(
        web_loader.trafilatura,
        "extract_metadata",
        lambda raw: types.SimpleNamespace(title="Release notes | Acme"),
    )

    # The only <h1> is "Intro" — a section heading, not a name the page gave itself.
    assert WebLoader.title_of(fetched(PAGE, "text/html")) == "Release notes | Acme"
