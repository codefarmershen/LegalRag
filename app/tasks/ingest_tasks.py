
import os
import logging
import pickle
import pdfplumber
import tempfile
from pdf2image import convert_from_path
from paddleocr import PaddleOCR
from langchain_text_splitters import RecursiveCharacterTextSplitter
import dashscope
from flask_socketio import SocketIO
from http import HTTPStatus
from langchain_core.documents import Document as LCDocument
from langchain_community.vectorstores import FAISS
from langchain_community.retrievers import BM25Retriever
from langchain_core.embeddings import Embeddings
from app.tasks.celery_app import celery_ext
from app.extensions import db
from app.models.core import Document, DocStatus, Chunk

logger = logging.getLogger(__name__)
logging.getLogger("ppocr").setLevel(logging.WARNING)

ocr_engine = PaddleOCR(use_angle_cls=True, lang="ch")


class NativeDashScopeEmbeddings(Embeddings):
    def __init__(self, model_name):
        self.model_name = model_name
        dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")

    def embed_documents(self, texts):
        embeddings = []
        batch_size = 10
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            resp = dashscope.TextEmbedding.call(model=self.model_name, input=batch)
            if resp.status_code == HTTPStatus.OK:
                batch_embs = sorted(resp.output['embeddings'], key=lambda x: x['text_index'])
                embeddings.extend([item['embedding'] for item in batch_embs])
            else:
                raise Exception(f"文档向量化失败: 状态码 {resp.status_code}")
        return embeddings

    def embed_query(self, text):
        resp = dashscope.TextEmbedding.call(model=self.model_name, input=text)
        if resp.status_code == HTTPStatus.OK:
            return resp.output['embeddings'][0]['embedding']
        else:
            raise Exception(f"提问向量化失败: 状态码 {resp.status_code}")


embeddings_model = NativeDashScopeEmbeddings(model_name="text-embedding-v4")
FAISS_URI = os.path.join(os.getcwd(), "legal_rag_milvus.db")


def extract_text_with_ocr(file_path):
    result = ocr_engine.ocr(file_path, cls=True)
    text_lines = []
    for idx in range(len(result)):
        res = result[idx]
        if res:
            for line in res:
                text_lines.append(line[1][0])
    return "\n".join(text_lines)


def extract_text_from_pdf_smart(file_path):
    """智能 PDF 提取：先尝试文本，如果文本极少则判定为扫描件，降级 OCR"""
    text = ""
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text: text += page_text + "\n"

    # 如果全文不到 50 个字，判定为扫描件图集
    if len(text.strip()) < 50:
        logger.warning(f"检测到高密度图片 PDF，启动降级 OCR 识别: {file_path}")
        text = ""
        images = convert_from_path(file_path)
        for img in images:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as temp_img:
                img.save(temp_img.name)
                text += extract_text_with_ocr(temp_img.name) + "\n"
    return text


def notify_frontend(doc_id, status):
    redis_url = os.environ.get('CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0')
    local_socket = SocketIO(message_queue=redis_url)
    local_socket.emit('doc_status_update', {'doc_id': str(doc_id), 'status': status})


@celery_ext.task(bind=True, max_retries=3)
def process_document_task(self, doc_id_str):
    from app import create_app
    app = create_app()

    with app.app_context():
        doc = Document.query.get(doc_id_str)
        if not doc: return f"Document {doc_id_str} not found."

        try:
            doc.status = DocStatus.PARSING
            db.session.commit()

            file_path = doc.file_url
            ext = os.path.splitext(file_path)[1].lower()
            extracted_text = ""

            logger.info(f"Start parsing document: {doc.title}")
            if ext == '.pdf':
                extracted_text = extract_text_from_pdf_smart(file_path)
            elif ext in ['.png', '.jpg', '.jpeg']:
                extracted_text = extract_text_with_ocr(file_path)
            else:
                raise ValueError(f"Unsupported file format: {ext}")

            text_splitter = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=100, length_function=len,
                                                           separators=["\n\n", "\n", "。", "！", "？", "，", "、", ""])
            chunk_texts = text_splitter.split_text(extracted_text)

            chunk_records = []
            for text in chunk_texts:
                chunk_records.append(Chunk(document_id=doc.id, content=text, page_no=1))

            db.session.add_all(chunk_records)
            db.session.flush()

            doc.status = DocStatus.EMBEDDING
            db.session.commit()
            logger.info(f"Start embedding {len(chunk_records)} chunks for {doc.title}...")

            lc_documents = []
            for chunk in chunk_records:
                lc_documents.append(LCDocument(
                    page_content=chunk.content,
                    metadata={"doc_id": str(chunk.document_id), "chunk_id": str(chunk.id),
                              "doc_type": doc.doc_type.value, "user_id": doc.user_id or "public"}
                ))

            index_path = "legal_rag_faiss_index"
            if os.path.exists(index_path) and os.path.exists(os.path.join(index_path, "index.faiss")):
                vector_store = FAISS.load_local(index_path, embeddings_model, allow_dangerous_deserialization=True)
                vector_store.add_documents(lc_documents)
            else:
                vector_store = FAISS.from_documents(lc_documents, embeddings_model)

            vector_store.save_local(index_path)

            # 构建并保存 BM25 索引
            logger.info("开始更新 BM25 关键词倒排索引...")
            all_chunks = db.session.query(Chunk, Document).join(Document, Chunk.document_id == Document.id).all()
            bm25_docs = []
            for chunk_obj, doc_obj in all_chunks:
                bm25_docs.append(
                    LCDocument(page_content=chunk_obj.content, metadata={"user_id": doc_obj.user_id or "public"}))
            if bm25_docs:
                bm25_retriever = BM25Retriever.from_documents(bm25_docs)
                with open(os.path.join(index_path, "bm25_index.pkl"), "wb") as f:
                    pickle.dump(bm25_retriever, f)
            logger.info("BM25 索引更新完毕！")

            doc.status = DocStatus.READY
            db.session.commit()

            notify_frontend(doc_id_str, "READY")
            return f"Success: {doc.title}"

        except Exception as e:
            logger.error(f"Error processing document {doc_id_str}: {str(e)}")
            db.session.rollback()
            doc = Document.query.get(doc_id_str)
            if doc:
                doc.status = DocStatus.FAILED
                db.session.commit()
                notify_frontend(doc_id_str, "FAILED")
            raise self.retry(exc=e, countdown=60)