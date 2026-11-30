from unittest.mock import patch

from core.config import CommonConfig, EmailConfig, LLMConfig
from sources.arxiv_source import ArxivSource


def test_keyword_search_sends_conference_and_arxiv_in_one_email(tmp_path):
    preprints = {"cs.AI": [
        {"arxiv_id": "2501.00001", "title": "Diffusion Policy", "abstract": "Existing preprint"},
        {"arxiv_id": "2501.00002", "title": "Robot Learning", "abstract": "Independent paper"},
        {"arxiv_id": "2501.00003", "title": "Vision for Robots", "abstract": "Independent paper"},
    ]}
    official_url = "https://iclr.cc/virtual/2025/poster/123"
    conference = {"title": "Diffusion policy!", "url": official_url, "venue": "iclr", "year": 2025}

    def inference(prompt, temperature):
        if "generate 3 to 6" in prompt:
            return 'json\n["diffusion policy", "robot learning"]'
        if "请评估" in prompt:
            score = {"Diffusion policy!": 5, "Robot Learning": 9, "Vision for Robots": 8}
            title = next(title for title in score if f"标题: {title}" in prompt)
            return '{"summary":"论文摘要","relevance":%d}' % score[title]
        assert "ICLR 2025" in prompt and "Robot Learning" in prompt
        return "<p>合并摘要</p>"

    with (
        patch("sources.base.GPT") as model,
        patch("sources.arxiv_source.fetch_papers_for_categories", return_value=preprints),
        patch("sources.arxiv_source.search_venue_papers", return_value=[conference]) as search,
        patch.object(ArxivSource, "_send_email_html") as send,
    ):
        model.return_value.inference.side_effect = inference
        source = ArxivSource(
            {"venues": ["iclr"], "venue_years": [2025], "max_papers": 2},
            LLMConfig("openai", "test-model"),
            CommonConfig("Robot learning", num_workers=1, state_dir=str(tmp_path)),
        )
        recs = source.send_email(EmailConfig("smtp.test", 465, "a@test", "b@test", "unused"))

    search.assert_called_once_with(["iclr"], [2025], ["diffusion policy", "robot learning"], 6,
                                   cache_dir=tmp_path / "fetch_cache" / "venue")
    assert [rec["title"] for rec in recs] == ["Robot Learning", "Diffusion policy!"]
    assert recs[1]["abstract"] == "Existing preprint"
    send.assert_called_once()
    html = send.call_args.args[0]
    assert "合并摘要" in html and "Robot Learning" in html and "ICLR 2025" in html
    assert official_url in html
