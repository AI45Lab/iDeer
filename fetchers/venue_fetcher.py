"""Search the official paper catalogs for ICLR, NeurIPS and CVPR."""

from datetime import datetime, timezone
from pathlib import Path
import re
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup
import requests

from core.cache_utils import atomic_write_json, safe_read_json
from core.config import PROJECT_ROOT


def _get(url, **kwargs):
    response = requests.get(url, timeout=(10, 60), **kwargs)
    response.raise_for_status()
    return response


def _iclr_papers(year):
    try:
        papers = _openreview_papers(year)
    except requests.HTTPError as error:
        if error.response.status_code != 403:
            raise
        papers = []
    if papers:
        return papers

    base = "https://iclr.cc/"
    prefix = f"/virtual/{year}/poster/"
    catalog = _catalog(urljoin(base, f"virtual/{year}/papers.html"))
    return [
        {"title": link.get_text(" ", strip=True), "authors": [], "url": urljoin(base, link["href"])}
        for link in catalog.select(f'li a[href^="{prefix}"]')
    ]


def _openreview_papers(year):
    venue_id = f"ICLR.cc/{year}/Conference"
    endpoint = "https://api2.openreview.net/notes"
    papers = []
    offset = 0
    while True:
        data = _get(endpoint, params={
            "content.venueid": venue_id, "limit": 1000, "offset": offset,
            "sort": "number:asc", "count": "true",
        }).json()
        notes = data["notes"]
        for note in notes:
            content = note["content"]
            papers.append({
                "title": content["title"]["value"],
                "authors": content.get("authors", {}).get("value", []),
                "abstract": content.get("abstract", {}).get("value", ""),
                "url": "https://openreview.net/forum?" + urlencode({"id": note["id"]}),
            })
        offset += len(notes)
        if not notes or offset >= data["count"]:
            return papers


def _catalog(url):
    return BeautifulSoup(_get(url).content, "html.parser")


def _neurips_papers(year):
    base = "https://proceedings.neurips.cc/"
    url = urljoin(base, f"paper_files/paper/{year}")
    catalog = _catalog(url)
    main_link = catalog.select_one('a[href$="-main-conference"]')
    if main_link:
        catalog = _catalog(urljoin(base, main_link["href"]))
    papers = []
    for link in catalog.select('a[title="paper title"][href]'):
        entry = link.find_parent("li")
        if entry.get("data-track", "conference") != "conference":
            continue
        authors = entry.select_one(".paper-authors, i")
        papers.append({
            "title": link.get_text(" ", strip=True),
            "authors": [name.strip() for name in authors.get_text().split(",")] if authors else [],
            "url": urljoin(base, link["href"]),
        })
    return papers


def _cvpr_papers(year):
    base = "https://openaccess.thecvf.com/"
    catalog = _catalog(urljoin(base, f"CVPR{year}?day=all"))
    papers = []
    for link in catalog.select("dt.ptitle a[href]"):
        details = link.find_parent("dt").find_next_sibling("dd")
        papers.append({
            "title": link.get_text(" ", strip=True),
            "authors": [author.get_text(" ", strip=True) for author in details.select("form a")] if details else [],
            "url": urljoin(base, link["href"]),
        })
    return papers


_CATALOGS = {"iclr": _iclr_papers, "neurips": _neurips_papers, "cvpr": _cvpr_papers}


def search_venue_papers(venues, years, query="", max_results=30, *, cache_dir=None):
    """Return up to max_results papers matching all query terms in title or available abstract.

    Supply an iterable of venue names and an iterable of four-digit years.
    An iterable of queries matches papers against any of the queries.
    Cache each complete catalog per UTC day independently of the query.
    """
    venues = list(dict.fromkeys(venue.strip().lower() for venue in venues))
    venues = list(dict.fromkeys("neurips" if venue == "nips" else venue for venue in venues))
    years = list(dict.fromkeys(str(year).strip() for year in years))
    if not venues or any(venue not in _CATALOGS for venue in venues):
        raise ValueError("Choose venues from iclr, neurips (nips), cvpr")
    if not years or any(not re.fullmatch(r"[0-9]{4}", year) for year in years):
        raise ValueError("Specify four-digit conference years")
    if max_results < 1:
        raise ValueError("max_results must be positive")

    today = datetime.now(timezone.utc).date().isoformat()
    root = Path(cache_dir) if cache_dir is not None else PROJECT_ROOT / "state" / "fetch_cache" / "venue"
    queries = [query] if isinstance(query, str) else query
    term_groups = [phrase.casefold().split() for phrase in queries]
    matches = []
    for venue in venues:
        for year in years:
            cache_path = str(root / today / f"{venue}-{year}.json")
            papers = safe_read_json(cache_path)
            if not isinstance(papers, list) or not papers:
                papers = _CATALOGS[venue](year)
                # An unpublished or unrecognizable catalog should be checked again next time.
                if papers:
                    atomic_write_json(cache_path, papers)
            for paper in papers:
                searchable = f"{paper['title']} {paper.get('abstract', '')}".casefold()
                if any(all(term in searchable for term in terms) for terms in term_groups):
                    matches.append({**paper, "venue": venue, "year": int(year)})
    return matches[:max_results]


def fetch_venue_abstract(paper):
    """Read the abstract from an official paper page when absent from its catalog."""
    if paper.get("abstract"):
        return paper["abstract"]
    page = _catalog(paper["url"])
    abstract = page.select_one({
        "iclr": ".abstract-text-inner",
        "neurips": ".paper-abstract, #abstract",
        "cvpr": "#abstract",
    }[paper["venue"]])
    return abstract.get_text(" ", strip=True) if abstract else ""
