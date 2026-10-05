from app.ingestion.fetching import SafeWebFetcher
from app.ingestion.service import WebpageIngestionService
from app.ingestion.webpage import WebpageAdapter
from app.retrieval.answering import AnswerService
from app.retrieval.contracts import RetrievalQuery
from app.retrieval.semantic import SemanticRetriever
from tests.intelligence_fakes import FakeEmbedding, FakeLLM, INTERPRETATION, answer_from_evidence
from tests.web_fakes import FakeResponse, FakeTransport
from tests.youtube_fakes import URL, ingestor, responses


def test_ingested_webpage_to_attributed_answer(service, article_html, public_dns, tmp_path):
    webpage = WebpageIngestionService(service, WebpageAdapter(SafeWebFetcher(transport=FakeTransport(FakeResponse(article_html)))))
    result = webpage.ingest("https://example.com/article", allow_network=True)
    assert result.success
    retriever = SemanticRetriever(service, FakeEmbedding(), cache_path=tmp_path / "web.npz")
    retriever.prepare()
    answer = AnswerService(retriever, FakeLLM(INTERPRETATION, answer_from_evidence)).ask(
        RetrievalQuery(text="Preserving knowledge", min_score=-1),
    )
    assert answer.success and answer.sources[0].document_id == result.document_id
    assert answer.sources[0].quote in service.get_document(result.document_id).content
    assert answer.sources[0].original_url == "https://example.com/article"


def test_ingested_youtube_to_attributed_timestamped_answer(service, public_dns):
    ingestion = ingestor(service, FakeTransport(*responses(segments=[("Python variables store values.", 45.5, 4.25)])))
    result = ingestion.ingest(URL, allow_network=True)
    assert result.success
    retriever = SemanticRetriever(service, FakeEmbedding())
    retriever.prepare()
    answer = AnswerService(retriever, FakeLLM(INTERPRETATION, answer_from_evidence)).ask(RetrievalQuery(text="Python variables"))
    assert answer.success and answer.sources[0].document_id == result.document_id
    assert answer.sources[0].locations[0].start_seconds == 45.5
    assert answer.sources[0].timestamp_url.endswith("&t=45s")
    assert answer.sources[0].quote in service.get_document(result.document_id).content
