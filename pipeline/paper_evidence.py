"""Collect limitations and related passages from supported open full texts."""

import re
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup


def full_text_url(source: str, paper: dict) -> str:
    pmcid = paper.get("pmcid") or ""
    if re.fullmatch(r"PMC\d+", pmcid):
        return f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"

    url = urlparse(paper.get("url") or "")
    arxiv_id = paper.get("arxiv_id") or ""
    if url.hostname in {"arxiv.org", "www.arxiv.org"}:
        arxiv_id = re.sub(r"^/(abs|pdf|html)/", "", url.path).removesuffix(".pdf")
    elif source == "huggingface":
        arxiv_id = paper.get("id") or url.path.removeprefix("/papers/")
    if re.fullmatch(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", arxiv_id):
        return f"https://arxiv.org/html/{arxiv_id}"
    return ""


def fetch_sections(url: str) -> list[dict[str, str]]:
    if not url:
        return []
    try:
        response = requests.get(url, timeout=8)
        response.raise_for_status()
    except requests.RequestException:
        return []

    document = BeautifulSoup(response.content, "html.parser")
    sections = []
    for section in document.select("section, sec"):
        heading = section.find(re.compile(r"^(h[1-6]|title)$"), recursive=False)
        if heading is None:
            continue
        title = heading.get_text(" ", strip=True)
        if not re.search(r"\b(limitations?|discussion|conclusions?|future work)\b", title, re.I):
            continue
        paragraphs = [
            paragraph.get_text(" ", strip=True)
            for paragraph in section.find_all("p")
            if paragraph.find_parent(["section", "sec"]) is section
        ]
        if any(paragraphs):
            sections.append({"section": title, "text": " ".join(paragraphs)[:3000]})
    sections.sort(key=lambda section: not bool(re.search(r"\blimitations?\b", section["section"], re.I)))
    return sections[:3]
