import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from html import escape
import json
import re

import requests

from sources.base import BaseSource
from core.config import LLMConfig, CommonConfig, PROJECT_ROOT
from fetchers.arxiv_fetcher import fetch_papers_for_categories
from fetchers.venue_fetcher import fetch_venue_abstract, search_venue_papers
from email_utils.base_template import get_stars
from email_utils.arxiv_template import get_paper_block_html


class ArxivSource(BaseSource):
    name = "arxiv"
    default_title = "Daily arXiv"
    SUMMARY_HAS_METRICS = False

    def __init__(self, source_args: dict, llm_config: LLMConfig, common_config: CommonConfig):
        super().__init__(source_args, llm_config, common_config)
        self.categories = source_args.get("categories", ["cs.AI"])
        self.max_entries = source_args.get("max_entries", 100)
        self.max_papers = source_args.get("max_papers", 60)
        self.venues = source_args.get("venues", [])
        self.venue_years = source_args.get("venue_years") or [
            self.run_datetime.year, self.run_datetime.year - 1,
        ]
        self.venue_cache_dir = PROJECT_ROOT / common_config.state_dir / "fetch_cache" / "venue"
        if self.venues:
            self.default_title = (
                "Daily arXiv & Conference Papers" if self.categories else "Daily Conference Papers"
            )

        self.papers_by_category = {}
        if not self.categories:
            return
        cache_key = f"papers_{'_'.join(sorted(self.categories))}_{self.max_entries}"
        cached = self._load_fetch_cache(cache_key)
        if cached is not None:
            self.papers_by_category = cached
        else:
            self.papers_by_category = fetch_papers_for_categories(
                self.categories,
                max_entries=self.max_entries,
            )
            if self.papers_by_category:
                self._save_fetch_cache(cache_key, self.papers_by_category)

    @staticmethod
    def add_arguments(parser: argparse.ArgumentParser):
        parser.add_argument(
            "--arxiv_categories", nargs="*", default=["cs.AI"],
            help="[arXiv] Categories to fetch (e.g. cs.AI cs.CL cs.CV). Pass no values to skip preprints.",
        )
        parser.add_argument(
            "--arxiv_max_entries", type=int, default=100,
            help="[arXiv] Max entries to fetch per category from arXiv listing",
        )
        parser.add_argument(
            "--arxiv_max_papers", type=int, default=60,
            help="[arXiv] Max papers to recommend after scoring",
        )
        parser.add_argument(
            "--arxiv_venues", nargs="*", choices=["iclr", "neurips", "cvpr"],
            default=[],
            help="[arXiv] Include these conferences in the same email.",
        )
        parser.add_argument(
            "--arxiv_venue_years", nargs="+", type=int,
            help="[arXiv] Conference years in priority order, defaults to current and previous year",
        )

    @staticmethod
    def extract_args(args) -> dict:
        return {
            "categories": args.arxiv_categories,
            "max_entries": args.arxiv_max_entries,
            "max_papers": args.arxiv_max_papers,
            "venues": args.arxiv_venues,
            "venue_years": args.arxiv_venue_years,
        }

    def get_max_items(self) -> int:
        return self.max_papers

    def fetch_items(self) -> list[dict]:
        seen: dict[str, dict] = {}
        for _cat, papers in self.papers_by_category.items():
            for paper in papers:
                aid = paper.get("arxiv_id", "")
                if aid and aid not in seen:
                    seen[aid] = paper
        print(f"[{self.name}] {len(seen)} unique papers after dedup across categories")
        if not self.venues:
            return list(seen.values())

        def title_key(paper):
            return "".join(re.findall(r"\w+", paper["title"].casefold()))

        arxiv_by_title = {title_key(paper): key for key, paper in seen.items()}
        conference_by_title = {}
        for paper in self._fetch_conference_papers():
            key = title_key(paper)
            if key in conference_by_title:
                continue
            preprint = seen.pop(arxiv_by_title.get(key), {})
            conference_by_title[key] = {
                **preprint, **paper,
                "abstract": paper.get("abstract") or preprint.get("abstract", ""),
            }
        return [*seen.values(), *conference_by_title.values()]

    def _conference_queries(self) -> list[str]:
        prompt = f"""Read the research interests below and generate 3 to 6 short English search phrases
for accepted conference papers. Use 1 to 3 distinctive words per phrase and cover the different
research interests. Return only a JSON array of strings. Example: ["diffusion policy", "robot learning"].

Research interests:
{self.description}
"""
        try:
            raw = self.model.inference(prompt, temperature=self.temperature).strip()
            raw = re.sub(r"^(?:```(?:json)?\s*|json\s*\n)|\s*```$", "", raw, flags=re.IGNORECASE)
            values = json.loads(raw)
            if not isinstance(values, list):
                raise ValueError("Expected a JSON array")
            queries = list(dict.fromkeys(value.strip().casefold() for value in values
                                         if isinstance(value, str) and value.strip()))[:6]
            if not queries:
                raise ValueError("No search phrases returned")
            return queries
        except Exception as error:
            print(f"[{self.name}] Conference keyword generation failed: {error}")
            return []

    def _fetch_conference_papers(self) -> list[dict]:
        queries = self._conference_queries()
        if not queries:
            return []

        def search(venue):
            for year in self.venue_years:
                try:
                    papers = search_venue_papers([venue], [year], queries, 6, cache_dir=self.venue_cache_dir)
                except (requests.RequestException, ValueError, OSError) as error:
                    print(f"[{self.name}] Conference search failed for {venue} {year}: {error}")
                    continue
                if papers:
                    return papers
            return []

        with ThreadPoolExecutor(max_workers=self.num_workers) as executor:
            return [paper for results in executor.map(search, self.venues) for paper in results]

    def select_recommendations(self, ranked: list[dict]) -> list[dict]:
        selected = super().select_recommendations(ranked)
        if len(selected) > 1:
            first_kind = bool(selected[0].get("venue"))
            if all(bool(paper.get("venue")) == first_kind for paper in selected):
                for paper in ranked[len(selected):]:
                    if bool(paper.get("venue")) != first_kind:
                        selected[-1] = paper
                        break
        return selected

    def get_item_cache_id(self, item: dict) -> str:
        if item.get("venue"):
            return "conference_" + sha256(item["url"].encode()).hexdigest()[:24]
        return "paper_" + item.get("arxiv_id", "unknown").replace("/", "_").replace(".", "_")

    def build_eval_prompt(self, item: dict) -> str:
        label = self._paper_label(item)
        if item.get("venue") and not item.get("abstract"):
            try:
                item["abstract"] = fetch_venue_abstract(item)
            except requests.RequestException as error:
                print(f"[{self.name}] Conference abstract unavailable for {item['url']}: {error}")
        prompt = """
            你是一个有帮助的学术研究助手，可以帮助我构建每日论文推荐系统。
            以下是我最近研究领域的描述：
            {}
        """.format(self.description)
        prompt += """
            论文来源：{}
            标题: {}
            摘要: {}
            如果未提供摘要，请仅根据标题判断主题相关性，明确说明摘要不可用。
        """.format(label, item["title"], item.get("abstract") or "未获取")
        prompt += """
            1. 总结这篇论文的主要内容。
            2. 请评估这篇论文与我研究领域的相关性，并给出 0-10 的评分。其中 0 表示完全不相关，10 表示高度相关。

            请按以下 JSON 格式给出你的回答：
            {
                "summary": "一段纯文本的中文总结（不要嵌套JSON/dict，直接写一段话）",
                "relevance": <你的评分>
            }
            重要：summary 必须是一段纯文本字符串，不要返回嵌套的 JSON 对象或字典。
            使用中文回答。
            直接返回上述 JSON 格式，无需任何额外解释。
        """
        return prompt

    def parse_eval_response(self, item: dict, response: str) -> dict:
        response = response.strip("```").strip("json")
        data = json.loads(response)
        result = {
            "title": item["title"],
            "arxiv_id": item.get("arxiv_id", ""),
            "abstract": item.get("abstract", ""),
            "summary": self._ensure_str(data["summary"]),
            "score": float(data["relevance"]),
            "pdf_url": item.get("pdf_url", ""),
            "url": item.get("url") or item.get("abstract_url", "") or item.get("pdf_url", ""),
        }
        if item.get("venue"):
            result.update(venue=item["venue"], year=item["year"], category=self._paper_label(item))
            if not result["abstract"]:
                result["summary"] = "暂无可用摘要，相关性评分基于论文标题。"
        return result

    @staticmethod
    def _paper_label(item: dict) -> str:
        venue = item.get("venue")
        if venue:
            name = "NeurIPS" if venue == "neurips" else venue.upper()
            return f"{name} {item['year']}"
        return "arXiv"

    def render_item_html(self, item: dict) -> str:
        rate = get_stars(item.get("score", 0))
        venue = bool(item.get("venue"))
        return get_paper_block_html(
            escape(item["title"]),
            rate,
            escape(self._paper_label(item) if venue else item.get("arxiv_id", "")),
            escape(item["summary"]),
            escape(item["url"] if venue else item.get("pdf_url", "")),
            id_label="会议" if venue else "arXiv ID",
            link_label="官方论文页" if venue else "PDF",
        )

    def get_theme_color(self) -> str:
        return "179,27,27"

    def get_section_header(self) -> str:
        title = self.default_title.removeprefix("Daily ") if self.venues else "arXiv Papers"
        if self.categories:
            title = f"{title} ({', '.join(self.categories)})"
        return f'<div class="section-title" style="border-bottom-color: #b31b1b;">📄 {escape(title)}</div>'

    def build_summary_overview(self, recommendations: list[dict]) -> str:
        lines = []
        for i, r in enumerate(recommendations):
            lines.append(
                f"{i + 1}. {r['title']} ({self._paper_label(r)}) "
                f"- Score: {r.get('score', 0)} - {r['summary']}"
            )
        return "\n".join(lines)

    def get_summary_prompt_template(self) -> str:
        return """
            请直接输出一段 HTML 片段，严格遵循以下结构，不要包含 JSON、Markdown 或多余说明：
            <div class="summary-wrapper">
              <div class="summary-section">
                <h2>论文研究趋势</h2>
                <p>分析今天论文体现的研究趋势，解释其与我研究兴趣的联系...</p>
              </div>
              <div class="summary-section">
                <h2>重点推荐</h2>
                <ol class="summary-list">
                  <li class="summary-item">
                    <div class="summary-item__header"><span class="summary-item__title">论文标题</span><span class="summary-pill">相关性</span></div>
                    <p><strong>推荐理由：</strong>...</p>
                    <p><strong>关键贡献：</strong>...</p>
                  </li>
                </ol>
              </div>
              <div class="summary-section">
                <h2>补充观察</h2>
                <p>值得持续关注的方向或潜在研究机会...</p>
              </div>
            </div>

            用中文撰写内容，重点推荐部分建议返回 3-5 篇论文，标明会议及年份（如适用）。
        """
