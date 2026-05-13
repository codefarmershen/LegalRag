
import os
import time
import logging
import pickle
import threading
from filelock import FileLock
from langchain_core.documents import Document as LCDocument
from langchain_community.vectorstores import FAISS
from langchain_community.retrievers import BM25Retriever
from app.shared.embeddings import embeddings_model

logger = logging.getLogger(__name__)

FAISS_INDEX_PATH = "legal_rag_faiss_index"

# ---- FAISS 内存缓存（避免每次查询都从磁盘加载）----
_faiss_cache = {"store": None, "mtime": 0.0}
_faiss_lock = threading.Lock()
FAISS_CACHE_TTL = 60  # 秒


def load_faiss_index():
    """加载 FAISS 索引（带内存缓存，文件修改后自动失效）"""
    index_file = os.path.join(FAISS_INDEX_PATH, "index.faiss")
    if not os.path.exists(index_file):
        return None

    mtime = os.path.getmtime(index_file)
    cached = _faiss_cache.get("store")
    cached_mtime = _faiss_cache.get("mtime", 0)

    if cached is not None and cached_mtime == mtime:
        return cached

    with _faiss_lock:
        # 双重检查
        if _faiss_cache.get("mtime") == mtime and _faiss_cache.get("store") is not None:
            return _faiss_cache["store"]
        store = FAISS.load_local(FAISS_INDEX_PATH, embeddings_model, allow_dangerous_deserialization=True)
        _faiss_cache["store"] = store
        _faiss_cache["mtime"] = mtime
        logger.info("FAISS 索引已加载到内存缓存")
        return store


def invalidate_faiss_cache():
    """写入新索引后调用，清除缓存"""
    with _faiss_lock:
        _faiss_cache["store"] = None
        _faiss_cache["mtime"] = 0.0


def rebuild_faiss_and_bm25(chunks_with_docs):
    """
    根据提供的 chunks_with_docs 列表重建 FAISS 和 BM25 索引。
    chunks_with_docs: list of (Chunk, Document) tuples
    """
    lock_path = os.path.join(FAISS_INDEX_PATH, "write.lock")
    os.makedirs(FAISS_INDEX_PATH, exist_ok=True)

    with FileLock(lock_path, timeout=120):
        # 重建 FAISS 索引
        lc_documents = []
        for chunk_obj, doc_obj in chunks_with_docs:
            lc_documents.append(LCDocument(
                page_content=chunk_obj.content,
                metadata={
                    "doc_id": str(chunk_obj.document_id),
                    "chunk_id": str(chunk_obj.id),
                    "doc_type": doc_obj.doc_type.value,
                    "user_id": doc_obj.user_id or "public"
                }
            ))

        if lc_documents:
            vector_store = FAISS.from_documents(lc_documents, embeddings_model)
            vector_store.save_local(FAISS_INDEX_PATH)
        else:
            # 没有文档时清除索引文件
            index_file = os.path.join(FAISS_INDEX_PATH, "index.faiss")
            if os.path.exists(index_file):
                os.remove(index_file)

        # 重建 BM25 索引
        bm25_docs = []
        for chunk_obj, doc_obj in chunks_with_docs:
            bm25_docs.append(LCDocument(
                page_content=chunk_obj.content,
                metadata={"user_id": doc_obj.user_id or "public"}
            ))
        if bm25_docs:
            bm25_retriever = BM25Retriever.from_documents(bm25_docs)
            bm25_path = os.path.join(FAISS_INDEX_PATH, "bm25_index.pkl")
            with open(bm25_path, "wb") as f:
                pickle.dump(bm25_retriever, f)
        else:
            bm25_path = os.path.join(FAISS_INDEX_PATH, "bm25_index.pkl")
            if os.path.exists(bm25_path):
                os.remove(bm25_path)

    invalidate_faiss_cache()
    logger.info(f"索引重建完成: {len(chunks_with_docs)} 个切片")
