from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

import electrical_design.hardware_evidence_research as research_module

BACKEND = Path(__file__).resolve().parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from electrical_design.hardware_evidence_research import (
    CallbackDiscoveryProvider,
    CallbackFetchProvider,
    CallbackSearchProvider,
    FetchArtifact,
    HardwareEvidenceResearchService,
    HtmlEvidenceParser,
    ResearchHit,
    SourceAuthorityTier,
)


def _authority(manufacturer: str, url: str, provider: str) -> str:
    if url.startswith("https://www.st.com/") or url.startswith("https://rushfpv.com/") or url.startswith("https://vendor.example/"):
        return SourceAuthorityTier.MANUFACTURER_TECHNICAL.value
    if provider in {"DigiKey", "Mouser", "Nexar/Octopart"}:
        return SourceAuthorityTier.AUTHORIZED_DISTRIBUTOR.value
    return SourceAuthorityTier.DISCOVERY_ONLY.value


def _pdf_bytes(text: str) -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    raw = document.tobytes()
    document.close()
    return raw


class FakeBrowser:
    name = "fake_browser"

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def render(self, url: str, *, timeout_seconds: float, max_bytes: int) -> FetchArtifact:
        self.calls.append((url, timeout_seconds, max_bytes))
        content = self.pages[url].encode("utf-8")
        return FetchArtifact(
            url=url,
            final_url=url,
            provider=self.name,
            content=content,
            content_type="text/html",
            rendered=True,
        )


def _service(*, native=(), search=(), pages=None, browser=None, mode="auto"):
    pages = dict(pages or {})

    def native_cb(**kwargs):
        return list(native)

    def search_cb(query, max_results):
        values = search(query) if callable(search) else search
        return list(values)[:max_results]

    def fetch_cb(*, url, timeout_seconds, max_bytes):
        value = pages[url]
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, tuple):
            content, content_type = value
        else:
            content = value
            content_type = "text/html"
        if isinstance(content, str):
            content = content.encode("utf-8")
        return {
            "content": content,
            "headers": {"Content-Type": content_type},
            "final_url": url,
        }

    return HardwareEvidenceResearchService(
        manufacturer_discovery_provider=CallbackDiscoveryProvider("native_manufacturer", native_cb),
        general_search_provider=CallbackSearchProvider("fake_search", search_cb),
        direct_fetch_provider=CallbackFetchProvider("fake_http", fetch_cb),
        browser_provider=browser,
        authority_resolver=_authority,
        search_mode=mode,
    )


def test_exact_stm32_like_mpn_found_from_manufacturer_site():
    url = "https://www.st.com/en/microcontrollers-microprocessors/stm32g0b1cb.html"
    service = _service(
        native=[{"url": url}],
        pages={url: ("<html><body><h1>STM32G0B1CBT6</h1><p>STMicroelectronics STM32G0B1 family microcontroller. 1.7 V to 3.6 V, I2C, SPI, UART.</p></body></html>", "text/html")},
    )
    result = service.research(
        {"exact_part": "STM32G0B1CBT6", "manufacturer": "STMicroelectronics"},
        {"mpn": "STM32G0B1CBT6", "manufacturer": "STMicroelectronics"},
        manufacturer_domain="st.com",
    )
    assert result.manufacturer_product_url == url
    assert any(doc.document_type == "html" and "STM32G0B1CBT6" in doc.text for doc in result.documents)
    assert not any(attempt.get("stage") == "general_web_search" for attempt in result.attempts), "auto mode should stop after authoritative native exact-MPN discovery"


def test_commercial_fpv_module_html_only_is_first_class_research_evidence():
    url = "https://rushfpv.com/products/tank-solo-vtx"
    html = """
    <html><head>
      <meta property="og:title" content="RUSH TANK SOLO VTX">
      <script type="application/ld+json">{"@type":"Product","name":"RUSH TANK SOLO VTX","mpn":"TANK-SOLO","sku":"RUSH-TANK-SOLO","brand":{"name":"RUSHFPV"}}</script>
    </head><body>
      <h1>RUSH TANK SOLO VTX</h1>
      <table><tr><th>Input Voltage</th><td>7 V - 36 V</td></tr><tr><th>Interface</th><td>SmartAudio UART</td></tr><tr><th>Connector</th><td>GND | VIN | VIDEO | TX</td></tr></table>
    </body></html>
    """
    service = _service(native=[{"url": url}], pages={url: (html, "text/html")})
    result = service.research(
        {"exact_part": "RUSH TANK SOLO VTX", "manufacturer": "RUSHFPV"},
        {"manufacturer": "RUSHFPV"},
        manufacturer_domain="rushfpv.com",
        search_mode="native",
    )
    assert result.manufacturer_product_url == url
    assert result.datasheet_url == ""
    document = result.documents[0]
    assert document.metadata["mpn"] == "TANK-SOLO"
    assert document.metadata["sku"] == "RUSH-TANK-SOLO"
    assert "UART" in document.engineering_facts["interfaces"]
    assert any("36 V" in item for item in document.engineering_facts["voltage_mentions"])
    assert document.tables


def test_manufacturer_page_requiring_browser_rendering_uses_bounded_fallback():
    url = "https://vendor.example/products/dynamic-module"
    shell = "<html><body><div id=\"root\"></div><script src=\"/a.js\"></script><script src=\"/b.js\"></script><script src=\"/c.js\"></script><script src=\"/d.js\"></script></body></html>"
    rendered = "<html><body><h1>DYNAMIC-42</h1><p>Vendor Example DYNAMIC-42 module. 5 V input. USB UART interface.</p></body></html>"
    browser = FakeBrowser({url: rendered})
    service = _service(native=[{"url": url}], pages={url: (shell, "text/html")}, browser=browser, mode="native")
    result = service.research(
        {"exact_part": "DYNAMIC-42", "manufacturer": "Vendor Example"},
        {"manufacturer": "Vendor Example", "mpn": "DYNAMIC-42"},
        manufacturer_domain="vendor.example",
    )
    assert result.manufacturer_product_url == url
    assert len(browser.calls) == 1
    assert result.documents[0].rendered is True
    assert "DYNAMIC-42" in result.documents[0].text


def test_manufacturer_html_linked_datasheet_is_fetched_parsed_and_selected():
    page_url = "https://vendor.example/products/abc123"
    pdf_url = "https://vendor.example/documents/abc123-datasheet.pdf"
    html = f'<html><body><h1>ABC123</h1><a href="{pdf_url}">ABC123 Datasheet</a><p>Vendor Example ABC123 product.</p></body></html>'
    pdf = _pdf_bytes("Vendor Example ABC123 Datasheet. Supply voltage 3.3 V. Interfaces: SPI and I2C.")
    service = _service(
        native=[{"url": page_url}],
        pages={page_url: (html, "text/html"), pdf_url: (pdf, "application/pdf")},
        mode="native",
    )
    result = service.research(
        {"exact_part": "ABC123", "manufacturer": "Vendor Example"},
        {"manufacturer": "Vendor Example", "mpn": "ABC123"},
        manufacturer_domain="vendor.example",
    )
    assert result.manufacturer_product_url == page_url
    assert result.datasheet_url == pdf_url
    assert any(doc.url == pdf_url and doc.document_type == "pdf" for doc in result.documents)
    page = next(doc for doc in result.documents if doc.url == page_url)
    assert any(item["url"] == pdf_url for item in page.engineering_facts["linked_technical_documents"])


def test_incorrect_guessed_url_escalates_to_goal_directed_search():
    guessed = "https://vendor.example/products/abc123-wrong"
    correct = "https://vendor.example/products/abc123"
    queries = []

    def search(query):
        queries.append(query)
        return [{"url": correct, "title": "ABC123 official"}]

    service = _service(
        native=[{"url": guessed}],
        search=search,
        pages={guessed: FileNotFoundError("404"), correct: ("<html><body><h1>ABC123</h1><p>Vendor Example official ABC123 product page.</p></body></html>", "text/html")},
        mode="auto",
    )
    result = service.research(
        {"exact_part": "ABC123", "manufacturer": "Vendor Example"},
        {"manufacturer": "Vendor Example", "mpn": "ABC123"},
        manufacturer_domain="vendor.example",
    )
    assert result.manufacturer_product_url == correct
    assert any('"ABC123" site:vendor.example' in query for query in queries)
    assert any(attempt.get("url") == guessed and attempt.get("status") == "error" for attempt in result.attempts)


def test_non_authoritative_search_result_is_discovery_only_not_final_authority():
    forum_url = "https://forum.example/posts/abc123-pinout"
    service = _service(
        native=[],
        search=[{"url": forum_url, "title": "ABC123 pinout", "snippet": "3.3 V SPI"}],
        pages={forum_url: ("<html><body>ABC123 3.3 V SPI</body></html>", "text/html")},
        mode="external",
    )
    result = service.research(
        {"exact_part": "ABC123", "manufacturer": "Vendor Example"},
        {"manufacturer": "Vendor Example", "mpn": "ABC123"},
        manufacturer_domain="vendor.example",
    )
    assert result.manufacturer_product_url == ""
    assert result.datasheet_url == ""
    hit = next(item for item in result.hits if item.url == forum_url)
    assert hit.authority_tier == SourceAuthorityTier.DISCOVERY_ONLY.value
    assert result.documents == []  # search snippets/pages never become canonical evidence


def test_search_snippet_is_never_parsed_as_engineering_fact():
    official_url = "https://vendor.example/products/abc123"
    service = _service(
        native=[],
        search=[{"url": official_url, "snippet": "FAKE 99 V SPI claim from search snippet"}],
        pages={official_url: ("<html><body><h1>ABC123</h1><p>Vendor Example official product page. 3.3 V I2C.</p></body></html>", "text/html")},
        mode="external",
    )
    result = service.research(
        {"exact_part": "ABC123", "manufacturer": "Vendor Example"},
        {"manufacturer": "Vendor Example", "mpn": "ABC123"},
        manufacturer_domain="vendor.example",
    )
    document = next(doc for doc in result.documents if doc.url == official_url)
    assert "99 V" not in document.text
    assert "SPI" not in document.engineering_facts["interfaces"]
    assert "I2C" in document.engineering_facts["interfaces"]


class _TimedClock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)


class _TimedHtmlParser:
    name = "timed_html"

    def __init__(self, clock):
        self.clock = clock
        self.delegate = HtmlEvidenceParser()

    def parse(self, artifact):
        self.clock.advance(1.0)
        return self.delegate.parse(artifact)


class _TimedBrowser:
    name = "timed_browser"

    def __init__(self, clock, page):
        self.clock = clock
        self.page = page

    def render(self, url, *, timeout_seconds, max_bytes):
        self.clock.advance(3.0)
        return FetchArtifact(
            url=url,
            final_url=url,
            provider=self.name,
            content=self.page.encode("utf-8"),
            content_type="text/html",
            rendered=True,
        )


def test_research_reports_provider_fetch_browser_and_parser_wall_clock(monkeypatch):
    clock = _TimedClock()
    monkeypatch.setattr(research_module.time, "monotonic", clock)
    url = "https://vendor.example/products/timed-42"
    shell = '<html><body><div id="root"></div><script></script><script></script><script></script><script></script></body></html>'
    rendered = '<html><body><h1>TIMED-42</h1><p>Vendor Example TIMED-42 module. 5 V UART.</p></body></html>'

    def native_cb(**kwargs):
        clock.advance(1.0)
        return [{"url": url}]

    def fetch_cb(*, url, timeout_seconds, max_bytes):
        clock.advance(2.0)
        return {
            "content": shell.encode("utf-8"),
            "headers": {"Content-Type": "text/html"},
            "final_url": url,
        }

    service = HardwareEvidenceResearchService(
        manufacturer_discovery_provider=CallbackDiscoveryProvider("timed_native", native_cb),
        direct_fetch_provider=CallbackFetchProvider("timed_http", fetch_cb),
        browser_provider=_TimedBrowser(clock, rendered),
        html_parser=_TimedHtmlParser(clock),
        authority_resolver=_authority,
        search_mode="native",
    )
    result = service.research(
        {"exact_part": "TIMED-42", "manufacturer": "Vendor Example"},
        {"mpn": "TIMED-42", "manufacturer": "Vendor Example"},
        manufacturer_domain="vendor.example",
    )

    assert result.manufacturer_product_url == url
    assert result.timings_ms == {
        "provider_time_ms": 1000,
        "fetch_time_ms": 2000,
        "browser_time_ms": 3000,
        "parsing_time_ms": 2000,
        "llm_time_ms": 0,
    }


def test_static_http_403_on_manufacturer_html_uses_browser_fallback():
    import urllib.error

    url = "https://vendor.example/products/browser-only"
    rendered = "<html><body><h1>BROWSER-42</h1><p>Vendor Example BROWSER-42. 5 V UART.</p></body></html>"
    browser = FakeBrowser({url: rendered})

    def native_cb(**kwargs):
        return [{"url": url}]

    def fetch_cb(*, url, timeout_seconds, max_bytes):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

    service = HardwareEvidenceResearchService(
        manufacturer_discovery_provider=CallbackDiscoveryProvider("native", native_cb),
        direct_fetch_provider=CallbackFetchProvider("http", fetch_cb),
        browser_provider=browser,
        authority_resolver=_authority,
        search_mode="native",
    )
    result = service.research(
        {"exact_part": "BROWSER-42", "manufacturer": "Vendor Example"},
        {"mpn": "BROWSER-42", "manufacturer": "Vendor Example"},
        manufacturer_domain="vendor.example",
    )

    assert result.manufacturer_product_url == url
    assert len(browser.calls) == 1
    assert result.documents[0].rendered is True


def test_deadline_exhaustion_returns_completed_partial_research_instead_of_discarding_it(monkeypatch):
    clock = _TimedClock()
    monkeypatch.setattr(research_module.time, "monotonic", clock)
    first = "https://vendor.example/products/abc123"
    second = "https://vendor.example/products/abc123-extra"

    def native_cb(**kwargs):
        return [{"url": first}, {"url": second}]

    def fetch_cb(*, url, timeout_seconds, max_bytes):
        clock.advance(1.0)
        return {
            "content": f"<html><body><h1>ABC123</h1><p>Vendor Example ABC123 at {url}. 3.3 V I2C.</p></body></html>".encode(),
            "headers": {"Content-Type": "text/html"},
            "final_url": url,
        }

    service = HardwareEvidenceResearchService(
        manufacturer_discovery_provider=CallbackDiscoveryProvider("native", native_cb),
        direct_fetch_provider=CallbackFetchProvider("http", fetch_cb),
        html_parser=_TimedHtmlParser(clock),
        authority_resolver=_authority,
        search_mode="native",
    )
    result = service.research(
        {"exact_part": "ABC123", "manufacturer": "Vendor Example"},
        {"mpn": "ABC123", "manufacturer": "Vendor Example"},
        manufacturer_domain="vendor.example",
        deadline_monotonic=2.25,
    )

    assert result.manufacturer_product_url == first
    assert any(document.url == first for document in result.documents)
    assert any(attempt.get("terminal_failure_reason") == "FETCH_TIMEOUT" for attempt in result.attempts)


def test_auto_general_search_gets_turn_before_distributor_lane():
    events = []
    guessed = "https://vendor.example/products/abc123-wrong"
    correct = "https://vendor.example/products/abc123"

    def native_cb(**kwargs):
        events.append("native")
        return [{"url": guessed, "provider": "native_manufacturer"}]

    def search_cb(query, max_results):
        events.append("search")
        return [{"url": correct, "provider": "fake_search", "title": "ABC123 official"}]

    def distributor_cb(**kwargs):
        events.append("distributor")
        return []

    def fetch_cb(*, url, timeout_seconds, max_bytes):
        if url == guessed:
            raise FileNotFoundError("404")
        return {
            "content": b"<html><body><h1>ABC123</h1><p>Vendor Example ABC123 official product page.</p></body></html>",
            "headers": {"Content-Type": "text/html"},
            "final_url": url,
        }

    service = HardwareEvidenceResearchService(
        manufacturer_discovery_provider=CallbackDiscoveryProvider("native_manufacturer", native_cb),
        distributor_providers=[CallbackDiscoveryProvider("DigiKey", distributor_cb)],
        general_search_provider=CallbackSearchProvider("fake_search", search_cb),
        direct_fetch_provider=CallbackFetchProvider("fake_http", fetch_cb),
        authority_resolver=_authority,
        search_mode="auto",
    )

    result = service.research(
        {"exact_part": "ABC123", "manufacturer": "Vendor Example"},
        {"manufacturer": "Vendor Example", "mpn": "ABC123"},
        manufacturer_domain="vendor.example",
    )

    assert result.manufacturer_product_url == correct
    assert events[:2] == ["native", "search"]
    assert "distributor" not in events, "authoritative public-search hit should avoid slower distributor work"
