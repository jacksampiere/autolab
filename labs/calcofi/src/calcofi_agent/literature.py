"""Literature search and retrieval. Runs on the host, which has the network access."""

import ipaddress
import json
import re
import socket
import time
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

import httpx

MAX_BYTES = 40_000_000
USER_AGENT = "autolab-research/0.1"
# Publishers often answer with a redirect or sign-in page instead of the paper.
MIN_PAPER_TEXT = 5_000
NOT_TEXT = re.compile(r"<(script|style)\b.*?</\1\s*>|<!--.*?-->|<[^>]+>", re.I | re.S)

# What a source may be. Anything else is treated as data, and needs approval.
DOCUMENT_TYPES = {
    "application/pdf": "pdf",
    "text/html": "html",
    "application/xhtml+xml": "html",
    "application/xml": "xml",
    "text/xml": "xml",
    "text/plain": "txt",
    "text/markdown": "txt",
    "application/json": "json",
    "application/ld+json": "json",
}
DATA_FILE = re.compile(
    r"\.(csv|tsv|nc|nc4|cdf|hdf|h5|mat|parquet|feather|xlsx?|zip|gz|tgz|tar|7z|rar|rds"
    r"|rdata|npy|npz|dbf|shp|sqlite|db|geojson)$",
    re.IGNORECASE,
)
# ERDDAP servers give the same dataset many formats. These ones only describe it.
ERDDAP_DATA = re.compile(r"/erddap/(tabledap|griddap|files)/", re.IGNORECASE)
ERDDAP_DESCRIPTION = re.compile(r"\.(html|das|dds|graph|help|info)$", re.IGNORECASE)
# A number, date, or missing value, as it appears in a table.
NUMBER = re.compile(r'"?[-+.]*\d[-+\d.:eE/TZ]*"?|nan|null|NA', re.IGNORECASE)
DOI = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)?(10\.\d{4,9}/\S+)$", re.I)


class SourceError(RuntimeError):
    """A source could not be retrieved."""


class NeedsApproval(SourceError):
    """The request would acquire data, which a person has to approve."""

    def __init__(self, what: str):
        super().__init__(
            f"{what} Acquiring data needs approval. If it matters to the "
            "investigation, ask with request_human. Pages that describe a dataset can "
            "be retrieved."
        )


@dataclass
class Source:
    url: str
    kind: str
    content: bytes
    # Addresses that were tried first, and why each failed.
    failures: list[str] = field(default_factory=list)


class Literature:
    def __init__(
        self, openalex_key: str, tavily_key: str, client: httpx.Client | None = None
    ):
        self._openalex_key = openalex_key
        self._tavily_key = tavily_key
        self._client = client or httpx.Client(
            timeout=60, headers={"User-Agent": USER_AGENT}
        )
        # Reported by OpenAlex and Tavily since this object was created.
        self.openalex_usd = 0.0
        self.tavily_credits = 0

    def search_papers(
        self,
        query: str,
        from_year: int | None = None,
        to_year: int | None = None,
        cites: str | None = None,
        match: str | None = None,
        limit: int = 10,
    ) -> list[dict]:
        """Search by "meaning" or "words". OpenAlex supports `cites` only by words."""
        match = match or ("words" if cites else "meaning")
        if match not in ("meaning", "words"):
            raise SourceError('match must be "meaning" or "words"')
        if cites and match == "meaning":
            raise SourceError('cites can only be used with match "words"')
        filters = []
        if from_year:
            filters.append(f"publication_year:>{from_year - 1}")
        if to_year:
            filters.append(f"publication_year:<{to_year + 1}")
        if cites:
            filters.append(f"cites:{self._work(cites)['id'].rsplit('/', 1)[-1]}")
        search = "search.semantic" if match == "meaning" else "search"
        parameters = {search: query, "per_page": max(1, min(limit, 25))}
        if filters:
            parameters["filter"] = ",".join(filters)
        return [_paper(work) for work in self._openalex("works", parameters)["results"]]

    def search_web(self, query: str, limit: int = 8) -> list[dict]:
        response = self._request(
            "POST",
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {self._tavily_key}"},
            json={"query": query, "max_results": max(1, min(limit, 20))},
        )
        self.tavily_credits += 1
        return [
            {key: item.get(key) for key in ("title", "url", "content")}
            for item in response.json()["results"]
        ]

    def cite(self, doi: str) -> dict:
        """Publisher metadata for a DOI, from the agency that registered it."""
        response = self._request(
            "GET",
            f"https://doi.org/{_doi(doi)}",
            headers={"Accept": "application/vnd.citationstyles.csl+json"},
            follow_redirects=True,
        )
        record = response.json()
        kept = ("DOI", "type", "title", "issued", "container-title", "volume", "issue")
        kept += ("page", "publisher")
        result = {key: record[key] for key in kept if record.get(key)}
        result["author"] = [
            " ".join(filter(None, [a.get("given"), a.get("family"), a.get("literal")]))
            for a in record.get("author", [])
        ]
        # Corrections and retractions.
        if record.get("update-to") or record.get("updated-by"):
            result["updates"] = record.get("updated-by") or record.get("update-to")
        return result

    def retrieve(self, source: str) -> Source:
        """Get a document by URL, or the best open copy of a paper by DOI."""
        source = source.strip()
        if not DOI.match(source):
            return self._download(source)
        work = self._work(source)
        places = [place for place in work.get("locations") or [] if place.get("is_oa")]
        addresses = [place["pdf_url"] for place in places if place.get("pdf_url")]
        if stored := (work.get("content_urls") or {}).get("pdf"):
            addresses.append(stored)
        addresses += [place.get("landing_page_url") for place in places]
        failures = []
        for address in dict.fromkeys(filter(None, addresses)):
            try:
                found = self._download(address)
                if found.kind == "html" and _visible_length(found) < MIN_PAPER_TEXT:
                    raise SourceError("Too little text to be the full paper")
            except SourceError as error:
                failures.append(f"{address}: {error}")
                continue
            return Source(found.url, found.kind, found.content, failures)
        tried = "\n".join(failures) or "No open copy is listed."
        raise SourceError(
            f"No full text available for {_doi(source)}.\n{tried}\n"
            f"Abstract: {_abstract(work) or 'not available'}"
        )

    def _download(self, url: str) -> Source:
        for _ in range(8):
            _check_address(url)
            try:
                with self._client.stream("GET", *self._authorize(url)) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["location"])
                        continue
                    if response.status_code >= 400:
                        raise SourceError(f"HTTP {response.status_code}")
                    if "content.openalex.org" in url:
                        self.openalex_usd += 0.01
                    return Source(url, _kind(url, response), _read(response))
            except httpx.HTTPError as error:
                raise SourceError(f"{type(error).__name__} for {url}") from error
        raise SourceError("Too many redirects")

    def _authorize(self, url: str) -> tuple:
        if urlsplit(url).hostname == "content.openalex.org":
            return (httpx.URL(url).copy_set_param("api_key", self._openalex_key),)
        return (url,)

    def _work(self, identifier: str) -> dict:
        if re.fullmatch(r"(https://openalex\.org/)?W\d+", identifier):
            return self._openalex(f"works/{identifier.rsplit('/', 1)[-1]}", {})
        return self._openalex(f"works/doi:{_doi(identifier)}", {})

    def _openalex(self, path: str, parameters: dict) -> dict:
        response = self._request(
            "GET",
            f"https://api.openalex.org/{path}",
            params={**parameters, "api_key": self._openalex_key},
        )
        result = response.json()
        self.openalex_usd += result.get("meta", {}).get("cost_usd") or 0
        return result

    def _request(self, method: str, url: str, **options: object) -> httpx.Response:
        name = urlsplit(url).hostname
        for attempt in range(3):
            if attempt:
                time.sleep(2**attempt)
            try:
                response = self._client.request(method, url, **options)
            except httpx.HTTPError as error:
                problem = f"{name}: {type(error).__name__}"
                continue
            if response.is_success:
                return response
            problem = f"{name} returned HTTP {response.status_code}"
            if response.status_code != 429 and response.status_code < 500:
                break
        raise SourceError(problem)


def looks_like_data(text: str) -> bool:
    """Whether text is mainly rows of numbers, or holds very many of them."""
    if text.lstrip()[:1] in ("{", "["):
        try:
            return _has_numeric_records(json.loads(text))
        except (ValueError, RecursionError):
            pass
    lines = [line for line in text.splitlines() if line.strip()]
    rows = 0
    for line in lines:
        cells = [cell for cell in re.split(r"[\s,;|]+", line) if cell]
        rows += len(cells) >= 2 and _mostly_numbers(cells)
    return rows >= 200 or (rows >= 30 and rows >= 0.8 * len(lines))


def _mostly_numbers(values: list) -> bool:
    numbers = [value for value in values if NUMBER.fullmatch(str(value))]
    return bool(numbers) and len(numbers) >= len(values) / 2


def _has_numeric_records(value: object) -> bool:
    """Whether any list in a JSON document, or mapping by date, is mostly numbers."""
    if isinstance(value, dict):
        children = list(value.values())
        records = list(value.items()) if _mostly_numbers(list(value)) else []
    elif isinstance(value, list):
        children = records = value
    else:
        return False
    numeric = sum(_mostly_numbers(_leaves(record)) for record in records)
    if numeric >= 30 and numeric >= 0.8 * len(records):
        return True
    return any(_has_numeric_records(child) for child in children)


def _leaves(value: object) -> list:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list | tuple):
        return [leaf for item in value for leaf in _leaves(item)]
    return [value]


def _check_address(url: str) -> None:
    """Refuse data files, and addresses on this machine or its local network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SourceError(f"Not a web address or DOI: {url}")
    path = unquote(parts.path)
    is_data_service = ERDDAP_DATA.search(path) and not ERDDAP_DESCRIPTION.search(path)
    if DATA_FILE.search(path) or (is_data_service and not path.endswith("/")):
        raise NeedsApproval(f"{url} is a data file.")
    try:
        found = socket.getaddrinfo(parts.hostname, None)
    except (OSError, UnicodeError) as error:
        raise SourceError(f"Cannot find {parts.hostname}") from error
    if not all(ipaddress.ip_address(entry[4][0]).is_global for entry in found):
        raise SourceError(f"{parts.hostname} is not a public address")


def _kind(url: str, response: httpx.Response) -> str:
    media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    disposition = response.headers.get("content-disposition", "")
    named = re.search(r'filename="?([^";]+)', disposition)
    if named and DATA_FILE.search(named[1].strip()):
        raise NeedsApproval(f"{url} downloads {named[1].strip()}.")
    if media_type in DOCUMENT_TYPES:
        return DOCUMENT_TYPES[media_type]
    # Some servers label every download as a generic file.
    if named and named[1].strip().lower().endswith(".pdf"):
        return "pdf"
    if media_type == "application/octet-stream" and url.lower().endswith(".pdf"):
        return "pdf"
    raise NeedsApproval(f"{url} has type {media_type or 'unknown'}, not a document.")


def _read(response: httpx.Response) -> bytes:
    content = bytearray()
    for chunk in response.iter_bytes():
        content += chunk
        if len(content) > MAX_BYTES:
            raise SourceError(f"Larger than {MAX_BYTES // 1_000_000} MB")
    return bytes(content)


def _visible_length(page: Source) -> int:
    text = NOT_TEXT.sub(" ", page.content.decode("utf-8", "replace"))
    return len(" ".join(text.split()))


def _doi(text: str) -> str:
    match = DOI.match(text.strip())
    if not match:
        raise SourceError(f"Not a DOI: {text}")
    return match[1]


def _abstract(work: dict) -> str:
    """OpenAlex stores abstracts as the positions of each word."""
    positions = work.get("abstract_inverted_index") or {}
    words = sorted((n, word) for word, places in positions.items() for n in places)
    return " ".join(word for _, word in words)


def _paper(work: dict) -> dict:
    authors = [a["author"]["display_name"] for a in work.get("authorships") or []]
    venue = (work.get("primary_location") or {}).get("source") or {}
    return {
        "title": work.get("title"),
        "authors": authors[:4] + (["et al."] if len(authors) > 4 else []),
        "year": work.get("publication_year"),
        "venue": venue.get("display_name"),
        "doi": (work.get("doi") or "").removeprefix("https://doi.org/") or None,
        "openalex_id": work["id"].rsplit("/", 1)[-1],
        "type": work.get("type"),
        "cited_by": work.get("cited_by_count"),
        "open_access": (work.get("open_access") or {}).get("is_oa"),
        "retracted": work.get("is_retracted"),
        "abstract": _abstract(work)[:1500] or None,
    }
