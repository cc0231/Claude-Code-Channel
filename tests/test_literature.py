import json

import pytest

import literature
from literature import Paper, papers_from_headings, pdf_name, pdf_urls, save_pdfs, send_pdfs, split_papers

ARXIV_PAPER = Paper("Cardio4D: a model", "https://arxiv.org/abs/2612.31452")


def test_paper_list_is_read_and_removed_from_the_post():
    listing = json.dumps([{"title": ARXIV_PAPER.title, "url": ARXIV_PAPER.url}] * 2)
    assert split_papers(f"**Top pick**\n\nText\n\nPAPERS_JSON: {listing}") == ("**Top pick**\n\nText", [ARXIV_PAPER])
    assert split_papers(f"Text\n\n```json\nPAPERS_JSON: {listing}\n```") == ("Text", [ARXIV_PAPER])
    assert split_papers("Nothing new today.\nPAPERS_JSON: []") == ("Nothing new today.", [])


@pytest.mark.parametrize("ending", ["", "\nPAPERS_JSON: [broken"])
def test_headings_are_used_when_the_list_is_missing_or_broken(ending):
    digest = (
        "Top pick: [x](https://arxiv.org/abs/2609.12997)\n\n"
        "## 1. Cardio4D: a model\n[paper](https://arxiv.org/abs/2612.31452), code: https://github.com/a/b\n\n"
        "## Sources checked\nhttps://github.com/a/b" + ending
    )
    text, papers = split_papers(digest)
    assert papers == [ARXIV_PAPER]
    assert "PAPERS_JSON" not in text


def test_heading_links_are_not_part_of_the_title():
    assert papers_from_headings("### 2) [A title](https://doi.org/10.1000/x1)\n") == [
        Paper("A title", "https://doi.org/10.1000/x1")
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://arxiv.org/abs/2612.31452",
        "https://arxiv.org/pdf/2612.31452.pdf",
        "https://arxiv.org/html/2612.31452?x=1",
        "https://doi.org/10.48550/arXiv.2612.31452",
    ],
)
def test_arxiv_links_lead_to_the_pdf(url):
    assert pdf_urls(url) == ["https://arxiv.org/pdf/2612.31452"]


def test_only_open_access_copies_are_used(monkeypatch):
    links = [
        {"documentStyle": "pdf", "availabilityCode": "OA", "url": "http://a.org/free.pdf"},
        {"documentStyle": "pdf", "availabilityCode": "S", "url": "https://a.org/subscribers.pdf"},
        {"documentStyle": "html", "availabilityCode": "OA", "url": "https://a.org/page"},
    ]
    locations = [
        {"is_oa": True, "pdf_url": "https://b.org/copy.pdf"},
        {"is_oa": False, "pdf_url": "https://b.org/closed.pdf"},
    ]

    def fetch(url):
        if "europepmc" in url:
            return json.dumps({"resultList": {"result": [{"fullTextUrlList": {"fullTextUrl": links}}]}}).encode()
        return json.dumps({"locations": locations}).encode()

    monkeypatch.setattr(literature, "fetch", fetch)
    assert pdf_urls("https://doi.org/10.1000/abc") == ["https://a.org/free.pdf", "https://b.org/copy.pdf"]


def test_only_real_pdfs_are_saved(monkeypatch, tmp_path):
    pages = {"https://arxiv.org/pdf/1": b"%PDF-1.7 content", "https://arxiv.org/pdf/2": b"<html>blocked</html>"}

    def fetch(url):
        if url not in pages:
            raise OSError("404")
        return pages[url]

    monkeypatch.setattr(literature, "fetch", fetch)
    papers = [Paper(f"Paper {number}: a/b", f"https://arxiv.org/abs/{number}") for number in (1, 2, 3)]
    saved, missing = save_pdfs(papers, tmp_path / "today")
    assert [path.name for path in saved] == ["Paper 1 a b.pdf"]
    assert saved[0].read_bytes().startswith(b"%PDF")
    assert missing == papers[1:]


def test_fetch_refuses_links_that_are_not_https():
    for url in ("http://a.org/x.pdf", "file:///C:/secret.pdf"):
        with pytest.raises(ValueError, match="https"):
            literature.fetch(url)


def test_file_names_are_safe():
    assert pdf_name('A: "b" <c>?*|\\ ../d') == "A b c .. d.pdf"
    assert pdf_name("///") == "paper.pdf"
    assert len(pdf_name("x" * 500)) < 120


def test_all_pdfs_go_out_as_one_message_without_text(tmp_path):
    calls = []

    class Client:
        def files_upload_v2(self, **options):
            calls.append(options)

    send_pdfs(Client(), "C1", [tmp_path / "a.pdf", tmp_path / "b.pdf"])
    assert len(calls) == 1
    assert calls[0].keys() == {"channel", "file_uploads"}
    assert [upload["filename"] for upload in calls[0]["file_uploads"]] == ["a.pdf", "b.pdf"]
