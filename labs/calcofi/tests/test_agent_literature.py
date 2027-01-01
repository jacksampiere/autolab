import json

import httpx
import pytest

from calcofi_agent import literature
from calcofi_agent.literature import (
    Literature,
    NeedsApproval,
    SourceError,
    looks_like_data,
)

PUBLIC, PRIVATE = "93.184.216.34", "127.0.0.1"


@pytest.fixture
def web(monkeypatch):
    """Serve responses by URL. Names starting with `internal` are on this machine."""
    pages = {}

    def resolve(host, port):
        address = PRIVATE if host.startswith("internal") else PUBLIC
        return [(2, 1, 6, "", (address, 0))]

    def answer(request):
        address = str(request.url).split("?")[0]
        status, headers, body = pages.get(address, (404, {}, b""))
        if isinstance(body, dict):
            return httpx.Response(status, headers=headers, json=body)
        return httpx.Response(status, headers=headers, content=body)

    monkeypatch.setattr(literature.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(literature.time, "sleep", lambda seconds: None)
    client = httpx.Client(transport=httpx.MockTransport(answer))
    return pages, Literature("openalex-key", "tavily-key", client)


def page(media_type, body=b"content", **headers):
    return 200, {"content-type": media_type, **headers}, body


ERDDAP = "https://data.example.org/erddap"


@pytest.mark.parametrize(
    "url, media_type",
    [
        ("https://a.org/methods", "text/html; charset=utf-8"),
        ("https://a.org/readme.txt", "text/plain"),
        ("https://a.org/record/1", "application/json"),
        (f"{ERDDAP}/info/casts/index.html", "text/html"),
        (f"{ERDDAP}/tabledap/casts.html", "text/html"),
        (f"{ERDDAP}/tabledap/casts.das", "text/plain"),
    ],
)
def test_documentation_on_data_repositories_is_available(web, url, media_type):
    pages, sources = web
    pages[url] = page(media_type)
    assert sources.retrieve(url).content == b"content"


@pytest.mark.parametrize(
    "url, response",
    [
        ("https://a.org/casts.csv", page("text/plain")),
        ("https://a.org/casts.nc", page("text/html")),
        ("https://a.org/download", page("text/csv")),
        ("https://a.org/download", page("application/zip")),
        ("https://a.org/get", page("application/octet-stream")),
        (
            "https://a.org/get",
            page(
                "text/plain", **{"content-disposition": 'attachment; filename="x.csv"'}
            ),
        ),
        (f"{ERDDAP}/tabledap/casts.htmlTable", page("text/html")),
        (f"{ERDDAP}/tabledap/casts.json", page("application/json")),
    ],
)
def test_data_needs_approval(web, url, response):
    pages, sources = web
    pages[url] = response
    with pytest.raises(NeedsApproval, match="request_human"):
        sources.retrieve(url)


MONTHS = " ".join(["-0.52"] * 12)


@pytest.mark.parametrize(
    "text",
    [
        "\n".join(f"1995-04-{n % 30:02} {n}.5, 33.{n}, NaN" for n in range(300)),
        "Monthly index\n" + "\n".join(f"{y} {MONTHS}" for y in range(1950, 2027)),
        "\n".join(["Some words"] * 300 + [f"| {n} | {n}.5 |" for n in range(250)]),
        json.dumps({"rows": [["1995-04-01", n, 33.1] for n in range(50)]}),
        json.dumps([{"time": f"{y}-01", "value": 1.5} for y in range(1950, 2027)]),
        json.dumps({"data": {f"{y}01": {"value": "0.5"} for y in range(1950, 2027)}}),
        json.dumps({"time": list(range(99)), "index": [0.5] * 99}),
    ],
    ids=["rows", "index", "table in page", "lists", "records", "by date", "columns"],
)
def test_numeric_records_are_recognized_as_data(text):
    assert looks_like_data(text)


@pytest.mark.parametrize(
    "text",
    [
        "\n".join(f"In {n} the net was 71 cm wide and towed." for n in range(300)),
        "\n".join(["A long explanation of methods."] * 60 + ["| 8 | 9 |"] * 40),
        json.dumps({"variables": [{"name": f"v{n}", "unit": "m"} for n in range(90)]}),
        json.dumps({"bbox": [-125, 30, -117, 38], "words": {"sea": [1, 5, 9]}}),
    ],
    ids=["prose", "small table", "metadata", "record"],
)
def test_documentation_is_not_mistaken_for_data(text):
    assert not looks_like_data(text)


@pytest.mark.parametrize(
    "url", ["http://internal.test/x", "file:///etc/passwd", "ftp://a.org/x", "nonsense"]
)
def test_private_addresses_are_refused(web, url):
    with pytest.raises(SourceError):
        web[1].retrieve(url)


def test_redirects_are_checked_too(web):
    pages, sources = web
    pages["https://a.org/x"] = (302, {"location": "http://internal.test/"}, b"")
    pages["http://internal.test/"] = page("text/html")
    with pytest.raises(SourceError, match="public"):
        sources.retrieve("https://a.org/x")


def test_a_doi_falls_back_to_the_next_open_copy(web):
    pages, sources = web
    work = {
        "id": "https://openalex.org/W1",
        "locations": [
            {"is_oa": True, "pdf_url": "https://blocked.org/1.pdf"},
            {"is_oa": True, "pdf_url": "https://open.org/1.pdf"},
        ],
    }
    pages["https://api.openalex.org/works/doi:10.1234/abc"] = (200, {}, work)
    pages["https://open.org/1.pdf"] = page("application/pdf")
    found = sources.retrieve("https://doi.org/10.1234/abc")
    assert found.kind == "pdf"
    assert "blocked.org" in found.failures[0]


def test_a_page_with_little_text_is_not_taken_for_the_paper(web):
    pages, sources = web
    work = {
        "id": "https://openalex.org/W1",
        "locations": [
            {"is_oa": True, "landing_page_url": "https://publisher.org/1"},
            {"is_oa": True, "landing_page_url": "https://archive.org/1"},
        ],
    }
    stub = b"<title>Redirecting</title><script>" + b"x = 1; " * 2000 + b"</script>"
    pages["https://api.openalex.org/works/doi:10.1234/abc"] = (200, {}, work)
    pages["https://publisher.org/1"] = page("text/html", stub)
    pages["https://archive.org/1"] = page("text/html", b"<p>" + b"plankton " * 1000)
    found = sources.retrieve("10.1234/abc")
    assert found.url == "https://archive.org/1"
    assert "publisher.org" in found.failures[0]


def test_a_closed_paper_gives_its_abstract(web):
    pages, sources = web
    work = {
        "id": "https://openalex.org/W1",
        "locations": [],
        "abstract_inverted_index": {"sea": [1], "The": [0]},
    }
    pages["https://api.openalex.org/works/doi:10.1234/abc"] = (200, {}, work)
    with pytest.raises(SourceError, match="The sea"):
        sources.retrieve("10.1234/abc")


def test_search_returns_references_and_counts_cost(web):
    pages, sources = web
    work = {
        "id": "https://openalex.org/W1",
        "title": "T",
        "doi": "https://doi.org/10.1/a",
    }
    body = {"meta": {"cost_usd": 0.001}, "results": [work]}
    pages["https://api.openalex.org/works"] = (200, {}, body)
    (paper,) = sources.search_papers("sea", from_year=2000)
    assert (paper["title"], paper["doi"]) == ("T", "10.1/a")
    assert sources.openalex_usd == 0.001


@pytest.mark.parametrize(
    "options, parameter, filters",
    [
        ({}, "search.semantic", None),
        ({"match": "words"}, "search", None),
        ({"cites": "W1"}, "search", "cites:W1"),
        (
            {"from_year": 2010, "to_year": 2020},
            "search.semantic",
            "publication_year:>2009,publication_year:<2021",
        ),
    ],
)
def test_search_is_by_meaning_unless_it_needs_words(options, parameter, filters):
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(
            200, json={"id": "https://openalex.org/W1", "results": []}
        )

    client = httpx.Client(transport=httpx.MockTransport(answer))
    Literature("openalex-key", "tavily-key", client).search_papers("sea", **options)
    sent = requests[-1].url.params
    assert sent[parameter] == "sea"
    assert ("search" in sent) != ("search.semantic" in sent)
    assert sent.get("filter") == filters


@pytest.mark.parametrize(
    "options", [{"match": "x"}, {"match": "meaning", "cites": "W1"}]
)
def test_unsupported_searches_are_explained(web, options):
    with pytest.raises(SourceError, match="match"):
        web[1].search_papers("sea", **options)


def test_errors_do_not_contain_keys(web):
    with pytest.raises(SourceError) as error:
        web[1].search_papers("sea")
    assert "openalex-key" not in str(error.value)
