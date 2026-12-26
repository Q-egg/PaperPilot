"""Free retrieval tests run with neither API credentials nor real network access."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from utils.literature.providers import Arxiv, DBLP, OpenAlex
from utils.literature.records import group_records, same_work
from utils.literature.transport import LiteratureHTTP, SearchError
from utils.search_utils import FreePaperSearch, MetadataResolver, SearchHit
from methods.agents.literature_review_agent import HybridLiteratureAgent

ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><id>http://arxiv.org/abs/1706.03762v7</id><title>Attention Is All You Need</title>
   <summary>A paper about attention.</summary><published>2017-06-12T01:00:00Z</published>
   <author><name>Ashish Vaswani</name></author></entry></feed>"""


def reply(json=None, status=200, content=ATOM, headers=None):
    mock = Mock(status_code=status, content=content, headers=headers or {})
    mock.json.return_value = json
    return mock


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.now = 100
        self.http = LiteratureHTTP(self.folder.name, ttl=120,
                                    clock=lambda: self.now, sleep=self.advance)
        api = patch("requests.get")
        self.get = api.start()
        self.addCleanup(api.stop)
        env = patch.dict(os.environ, {"OPENALEX_API_KEY": "", "SEMANTIC_SCHOLAR_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.preprint = list(Arxiv.read(reply()))[0]

    def advance(self, seconds):
        self.now += seconds

    def test_cache_across_instances_expiry_and_rate(self):
        self.get.return_value = reply()
        arxiv = Arxiv(self.http)
        first = arxiv.search("attention", "2020-01")
        self.assertEqual(first[0].arxiv, "1706.03762")
        self.assertEqual(Arxiv(LiteratureHTTP(self.folder.name, clock=lambda: self.now))
                         .search("attention", "2020-01"), first)
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(arxiv.search("attention", "2017-06"), [])
        arxiv.search("transformer", "2020-01")
        self.assertGreaterEqual(self.now, 103.1)
        self.advance(130)
        arxiv.search("attention", "2020-01")
        self.assertEqual(self.get.call_count, 3)

    def test_concurrent_identical_queries(self):
        self.get.return_value = reply()
        engine = FreePaperSearch(self.http, providers=[Arxiv(self.http)])
        with ThreadPoolExecutor(max_workers=5) as pool:
            batches = list(pool.map(lambda q: engine.search(q, "2022-01"),
                                    [" Attention ", "attention", "ATTENTION"] * 3))
        self.assertTrue(all(b == batches[0] for b in batches))
        self.assertEqual(self.get.call_count, 1)

    def test_cooldown_isolated_and_recovery(self):
        self.get.side_effect = [reply({}, 429, headers={"Retry-After": "40"}), reply(), reply({"results": []})]
        alex = OpenAlex(self.http)
        with self.assertRaisesRegex(SearchError, "429"):
            alex.search("test", "2025-01")
        with self.assertRaisesRegex(SearchError, "cooling"):
            alex.search("test", "2025-01")
        self.assertTrue(Arxiv(self.http).search("test", "2025-01"))
        self.advance(41)
        self.assertEqual(alex.search("test", "2025-01"), [])
        self.assertEqual(self.get.call_count, 3)

    def test_openalex_pending_key_and_no_cached_secret(self):
        os.environ["OPENALEX_API_KEY"] = "pending-key-test"
        self.get.side_effect = [reply({"code": "key_not_activated"}, 403),
                                reply({"results": [{"id": "https://openalex.org/W1",
                                      "title": "One", "publication_year": 2019,
                                      "abstract_inverted_index": {"B": [1], "A": [0, 2]}}]})]
        result = OpenAlex(self.http).search("one", "2020-01")
        self.assertEqual(result[0].abstract, "A B A")
        self.assertNotIn("Authorization", self.get.call_args.kwargs["headers"])
        self.assertNotIn(b"pending-key-test", (Path(self.folder.name) / "openalex.sqlite").read_bytes())

    def test_id_conflicts_and_title_fallback(self):
        one = replace(self.preprint, arxiv="", doi="https://doi.org/10.1000/ABC", engine="crossref")
        two = replace(one, doi="10.1000/abc", title="Another title")
        anonymous = replace(one, doi="", url="https://other.org", title="ATTENTION IS ALL YOU NEED!")
        other = replace(one, doi="10.1000/conflict")
        self.assertTrue(same_work(one, two))
        self.assertTrue(same_work(one, anonymous))
        self.assertFalse(same_work(one, other))
        self.assertFalse(same_work(one, replace(anonymous, authors=("Someone Else",))))
        self.assertEqual(len(group_records([one, anonymous, other])), 2)
        self.assertTrue(same_work(self.preprint, replace(two, doi="10.48550/arXiv.1706.03762")))

    def test_crossref_fallback(self):
        fail = Mock()
        fail.search.side_effect = SearchError("HTTP 503")
        self.get.return_value = reply({"message": {"items": [
            {"DOI": "10.1000/example", "title": ["Example"], "published": {"date-parts": [[2019]]},
             "author": [{"family": "Li"}], "abstract": "<p>Example paper</p>"}
        ]}})
        hits = FreePaperSearch(self.http, providers=[fail]).search("demo", "2020-01")
        self.assertEqual(hits[0].records[0].abstract, "Example paper")

    def test_dblp_and_single_source(self):
        self.get.return_value = reply({"result": {"hits": {"hit": [{"info": {
            "title": "Test.", "year": "2017", "authors": {"author": {"text": "Li 0001"}},
            "venue": "ICML", "url": "https://dblp.org/rec/test"
        }}]}}})
        self.assertEqual(DBLP(self.http).search("test", "2023-02")[0].authors, ("Li",))
        hit = SearchHit((self.preprint,))
        verifier = Mock(side_effect=SearchError("s2: 429"))
        records = MetadataResolver(self.http, verifier).resolve(hit, "2024-01")
        agent = HybridLiteratureAgent("", "", "", "", self.folder.name)
        paper = agent._build_paper(records, [("Introduction", "reason", "attention", hit)])
        self.assertEqual(paper.verification, "single_source")
        self.assertIsNone(paper.citation_count)
        self.assertIn("@misc", agent._generate_bibtex([paper]))
        self.assertIsNone(agent._build_paper([replace(self.preprint, abstract="")], []))

    def test_cross_section_dedup_and_version_preference(self):
        formal = replace(self.preprint, engine="crossref", arxiv="", title="Attention is all you need.",
                         url="https://doi.org/10.1000/demo", venue="Example conference", year=2018,
                         doi="10.1000/demo", abstract="")
        agent = HybridLiteratureAgent("", "", "", "", self.folder.name)
        one, two = SearchHit((self.preprint,)), SearchHit((formal,))
        agent.resolver = Mock()
        agent.resolver.resolve.return_value = [formal, self.preprint]
        agent._discover_candidates = lambda task, cutoff: [
            (one if task["section"] == "Intro" else two, "test", "attention")]
        registry = {}
        agent._execute_tasks_in_parallel(
            [{"section": "Intro", "focus": "test"}, {"section": "Methods", "focus": "test"}],
            registry, "2024-01")
        self.assertEqual(agent.resolver.resolve.call_count, 1)
        paper = registry["doi:10.1000/demo"]
        self.assertEqual(paper.sections, ["Intro", "Methods"])
        self.assertEqual(paper.venue, "Example conference")
        self.assertEqual(paper.abstract_source, "arxiv")
        self.assertEqual(len(paper.sources), 2)

    def test_all_providers_unavailable(self):
        self.get.return_value = reply({}, 503)
        self.assertEqual(FreePaperSearch(self.http).search("test", "2020-01"), [])
        self.assertEqual(self.get.call_count, 4)

    def test_citation_evaluator_during_throttling(self):
        from autoraters.citation_f1 import ReferenceF1V1Evaluator
        evaluator = ReferenceF1V1Evaluator(log_folder=self.folder.name)
        evaluator.search = Mock()
        evaluator.search.search.return_value = [SearchHit((self.preprint,))]
        with patch("autoraters.citation_f1.s2_title_search", side_effect=SearchError("s2: 429")):
            result = evaluator._fetch_paper_id(self.preprint.title)
            self.assertEqual(result["fetched_paper_id"], "arxiv:1706.03762")
            self.assertEqual(evaluator._fetch_paper_id(self.preprint.title), result)
            self.assertEqual(evaluator.search.search.call_count, 1)
