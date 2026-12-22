import json
import logging
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

PAPER_LIST_MARKER = "PAPERS_JSON:"
PAPER_LIST_INSTRUCTION = f"""

After the digest, add one last line for the program that saves the PDFs. It is removed before posting:
{PAPER_LIST_MARKER} [{{"title": "<paper title>", "url": "<direct arXiv, bioRxiv, medRxiv, DOI, PubMed or PMC link>"}}]
List every paper the digest reports as an item, once each, including borderline items. Leave out known baselines and
papers mentioned only for comparison. If there are none, write {PAPER_LIST_MARKER} []"""

MAX_PDF_BYTES = 80_000_000
HEADERS = {"User-Agent": "literature-digest/1.0"}
ARXIV = re.compile(
    r"arxiv\.org/(?:abs|pdf|html)/([\w.\-/]+?)(?:\.pdf)?(?:[?#].*)?$|10\.48550/arxiv\.([\w.\-/]+)", re.IGNORECASE
)
PREPRINT = re.compile(r"https?://(?:www\.)?((?:bio|med)rxiv\.org/content/10\.\d+/[\d.]+v\d+)", re.IGNORECASE)
PMC = re.compile(r"\b(PMC\d+)\b", re.IGNORECASE)
PUBMED = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)")
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s?#\"<>]+)")
MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)|(https?://[^\s)>\]]+)")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Paper:
    title: str
    url: str


def is_paper_link(url: str) -> bool:
    return any(pattern.search(url) for pattern in (ARXIV, PREPRINT, PMC, PUBMED, DOI))


def papers_from_headings(digest: str) -> list[Paper]:
    papers = {}
    for section in re.split(r"^#+ ", digest, flags=re.MULTILINE)[1:]:
        heading = section.split("\n", 1)[0]
        title = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", heading).strip("*# ")
        links = [match[2] or match[3] for match in MARKDOWN_LINK.finditer(section)]
        paper_links = [url for url in links if is_paper_link(url)]
        if paper_links:
            papers.setdefault(paper_links[0], Paper(re.sub(r"^\d+[.)]\s*", "", title), paper_links[0]))
    return list(papers.values())


def split_papers(digest: str) -> tuple[str, list[Paper]]:
    text, marker, listing = digest.rpartition(PAPER_LIST_MARKER)
    if not marker:
        return digest, papers_from_headings(digest)
    text = text.rstrip().removesuffix("```json").removesuffix("```").rstrip("`*- \n")
    try:
        entries = json.loads(listing[listing.index("[") : listing.rindex("]") + 1])
        papers = [Paper(str(entry["title"]), str(entry["url"])) for entry in entries]
    except (ValueError, KeyError, TypeError):
        logger.warning("Could not read the paper list, using the headings instead: %s", listing[:300])
        return text, papers_from_headings(text)
    return text, list({paper.url: paper for paper in papers}.values())


def fetch(url: str, limit: int = MAX_PDF_BYTES) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"not an https link: {url}")
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=60) as response:
        content = response.read(limit + 1)
    if len(content) > limit:
        raise ValueError(f"larger than {limit} bytes: {url}")
    return content


def open_access_pdfs(query: str, doi: str | None) -> list[str]:
    urls = []
    search = urllib.parse.urlencode({"query": query, "format": "json", "resultType": "core"})
    sources = [f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{search}"]
    if doi:
        sources.append(f"https://api.openalex.org/works/doi:{urllib.parse.quote(doi, safe='/')}")
    for source in sources:
        try:
            answer = json.loads(fetch(source))
        except (OSError, ValueError) as e:
            logger.info("Open-access lookup failed for %s: %s", source, e)
            continue
        for result in answer.get("resultList", {}).get("result", [])[:1]:
            links = (result.get("fullTextUrlList") or {}).get("fullTextUrl", [])
            urls += [
                link["url"] for link in links if link.get("documentStyle") == "pdf" and link.get("availabilityCode") != "S"
            ]
        urls += [location.get("pdf_url") for location in answer.get("locations", []) if location.get("is_oa")]
    return [url.replace("http://", "https://", 1) for url in urls if url]


def pdf_urls(url: str) -> list[str]:
    arxiv = ARXIV.search(url)
    if arxiv:
        return [f"https://arxiv.org/pdf/{arxiv[1] or arxiv[2]}"]
    urls = []
    preprint, pmc, pubmed, doi = PREPRINT.search(url), PMC.search(url), PUBMED.search(url), DOI.search(url)
    if urllib.parse.urlparse(url).path.lower().endswith(".pdf"):
        urls.append(url)
    if preprint:
        urls.append(f"https://www.{preprint[1]}.full.pdf")
    if pmc:
        urls.append(f"https://europepmc.org/articles/{pmc[1].upper()}?pdf=render")
    if pubmed:
        urls += open_access_pdfs(f"EXT_ID:{pubmed[1]} AND SRC:MED", None)
    if doi:
        name = re.sub(r"(v\d+)?(\.full)?(\.pdf)?$", "", doi[1]) if preprint else doi[1].rstrip("/.")
        urls += open_access_pdfs(f'DOI:"{name}"', name)
    return list(dict.fromkeys(urls))


def pdf_name(title: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r"[^\w\s.,()+-]", " ", title)).strip(" .")
    return f"{name[:110].strip(' .') or 'paper'}.pdf"


def save_pdf(paper: Paper, folder: Path) -> Path | None:
    try:
        candidates = pdf_urls(paper.url)
    except (OSError, ValueError):
        logger.exception("Could not look up a PDF for %s", paper.url)
        return None
    for url in candidates:
        try:
            content = fetch(url)
        except (OSError, ValueError) as e:
            logger.info("PDF download failed for %s: %s", url, e)
            continue
        if content.startswith(b"%PDF"):
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / pdf_name(paper.title)
            path.write_bytes(content)
            return path
        logger.info("Not a PDF: %s", url)
    return None


def save_pdfs(papers: list[Paper], folder: Path) -> tuple[list[Path], list[Paper]]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(lambda paper: save_pdf(paper, folder), papers))
    saved = list(dict.fromkeys(path for path in paths if path))
    return saved, [paper for paper, path in zip(papers, paths, strict=True) if not path]


def send_pdfs(client, channel: str, paths: list[Path]) -> None:
    uploads = [{"file": str(path), "filename": path.name, "title": path.stem} for path in paths]
    client.files_upload_v2(channel=channel, file_uploads=uploads)
