"""Bind local vector operations to a configured project collection."""

from functools import lru_cache, partial
from threading import Lock

from research_core.rag import vector_retriever, vector_store
from research_core.rag.embedding import Encoder
from server.config import settings

_init = Lock()


@lru_cache(maxsize=1)
def _encoder():
    return Encoder(settings().models)


def encoder():
    with _init:
        return _encoder()


@lru_cache(maxsize=1)
def client():
    import chromadb
    from chromadb.config import Settings

    cfg = settings()
    return chromadb.HttpClient(
        host=cfg.chroma_host, port=cfg.chroma_port, settings=Settings(anonymized_telemetry=False)
    )


def collection(scope):
    # A separate collection per project keeps even the nearest-neighbour candidates scoped.
    return client().get_or_create_collection(
        "paper-e5-" + scope[:48], embedding_function=None, configuration={"hnsw": {"space": "cosine"}}
    )


def replace_vectors(scope, doc_id, passages):
    vector_store.replace_vectors(collection(scope), encoder(), doc_id, passages)


@lru_cache(maxsize=48)
def _centroids(scope, samples):
    return vector_retriever.centroids(collection(scope), samples)


def nearest(scope, query, size, rows=None, *, samples=None):
    return vector_retriever.nearest(
        collection(scope), encoder(), query, size, rows, partial(_centroids, scope), samples=samples
    )
