
import os
import logging
import pickle
import pdfplumber
from pdf2image import convert_from_path
from app.tasks.ocr_tasks import legal_ocr_engine
from langchain_text_splitters import RecursiveCharacterTextSplitter


from filelock import FileLock
from langchain_core.documents import Document as LCDocument
from langchain_community.vectorstores import FAISS
from langchain_community.retrievers import BM25Retriever
from app.tasks.celery_app import celery_ext
from app.extensions import db
from app.models.core import Document, DocStatus, Chunk
from app.shared.embeddings import embeddings_model
import numpy as np
import cv2

logger = logging.getLogger(__name__)

def extract_text_with_ocr(file_path):
    # 调用封装好的引擎，它会自动过滤脏数据
    return legal_ocr_engine.extract_text(file_path)


def extract_text_from_pdf_smart(file_path):
    """智能 PDF 提取：先尝试文本，如果文本极少则判定为扫描件，降级 OCR"""
    text = ""
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text: text += page_text + "\n"

        # # windows环境
        # # 如果全文不到 50 个字，判定为扫描件图集
        # if len(text.strip()) < 50:
        #     logger.warning(f"检测到高密度图片 PDF，启动降级 OCR 识别: {file_path}")
        #     text = ""
        #
        #     # 针对 Windows 开发环境的特调
        #     POPPLER_PATH = r"C:\poppler-24.02.0\Library\bin"
        #     images = convert_from_path(file_path, poppler_path=POPPLER_PATH)
        #
        #     for img in images:
        #         # 强行将图片转为标准的 RGB 模式 (剥离可能存在的 Alpha 透明通道)
        #         img_rgb = img.convert('RGB')
        #
        #         # 转为 Numpy 数组
        #         img_ndarray = np.array(img_rgb)
        #
        #         # 转为 OpenCV 标准的 BGR 格式，这是深度学习视觉模型最稳定的输入格式
        #         img_bgr = cv2.cvtColor(img_ndarray, cv2.COLOR_RGB2BGR)
        #
        #         # 传入 OCR
        #         text += legal_ocr_engine.extract_text(img_bgr) + "\n"

        # centos环境
        # 如果全文不到 50 个字，判定为扫描件图集
        if len(text.strip()) < 50:
            logger.warning(f"检测到高密度图片 PDF，启动降级 OCR 识别: {file_path}")
            text = ""

            # 将这里的路径替换为你第一步中找到的 pdftoppm 所在的目录
            # CentOS 通常安装在 /usr/bin 下
            POPPLER_PATH = "/usr/bin"

            try:
                images = convert_from_path(file_path, poppler_path=POPPLER_PATH)

                for img in images:
                    # 强行将图片转为标准的 RGB 模式 (剥离可能存在的 Alpha 透明通道)
                    img_rgb = img.convert('RGB')

                    # 转为 Numpy 数组
                    img_ndarray = np.array(img_rgb)

                    # 关键一步：转为 OpenCV 标准的 BGR 格式，这是深度学习视觉模型最稳定的输入格式
                    img_bgr = cv2.cvtColor(img_ndarray, cv2.COLOR_RGB2BGR)

                    # 传入 OCR
                    text += legal_ocr_engine.extract_text(img_bgr) + "\n"
            except Exception as e:
                logger.error(f"PDF转图片失败，请检查Poppler路径: {e}")
                raise
    return text


def notify_frontend(doc_id, status):
    from app.shared.socket_emitter import get_emitter
    get_emitter().emit('doc_status_update', {'doc_id': str(doc_id), 'status': status})

def notify_progress(doc_id, progress):
    from app.shared.socket_emitter import get_emitter
    get_emitter().emit('doc_progress_update', {'doc_id': str(doc_id), 'progress': progress})


@celery_ext.task(bind=True, max_retries=1, time_limit=300, soft_time_limit=270)
def process_document_task(self, doc_id_str):
    # 依赖 init_celery() 设置的 ContextTask 提供 app context，不再重复 create_app()
    doc = Document.query.get(doc_id_str)
    if not doc: return f"Document {doc_id_str} not found."

    try:
        logger.info(f"开始处理文档: {doc.title}")
        doc.status = DocStatus.PARSING
        db.session.commit()
        notify_progress(doc_id_str, 10)

        file_path = doc.file_url
        ext = os.path.splitext(file_path)[1].lower()
        extracted_text = ""

        if ext == '.pdf':
            extracted_text = extract_text_from_pdf_smart(file_path)
        elif ext in ['.png', '.jpg', '.jpeg']:
            extracted_text = extract_text_with_ocr(file_path)
        else:
            raise ValueError(f"Unsupported file format: {ext}")

        text_splitter = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=100, length_function=len,
                                                       separators=["\n\n", "\n", "。", "！", "？", "，", "、", ""])
        chunk_texts = text_splitter.split_text(extracted_text)

        if not chunk_texts:
            raise ValueError("文档解析后未提取到任何有效文本。可能是图片全是噪点、极度模糊或格式不支持。")
        chunk_records = []

        for text in chunk_texts:
            chunk_records.append(Chunk(document_id=doc.id, content=text, page_no=1))

        db.session.add_all(chunk_records)
        db.session.flush()

        doc.status = DocStatus.EMBEDDING
        db.session.commit()
        logger.info(f"文档切片完成: {doc.title} -> {len(chunk_records)} 个切片")
        notify_progress(doc_id_str, 30)

        lc_documents = []
        for chunk in chunk_records:
            lc_documents.append(LCDocument(
                page_content=chunk.content,
                metadata={"doc_id": str(chunk.document_id), "chunk_id": str(chunk.id),
                          "doc_type": doc.doc_type.value, "user_id": doc.user_id or "public"}
            ))

        index_path = "legal_rag_faiss_index"
        lock_path = os.path.join(index_path, "write.lock")
        os.makedirs(index_path, exist_ok=True)

        def _on_batch_done(batch_no, total_batches):
            progress = 30 + int(60 * batch_no / total_batches)
            notify_progress(doc_id_str, progress)

        embeddings_model.progress_callback = _on_batch_done
        try:
            # 在锁外准备 BM25 数据（DB 查询 + 内存构建，不涉及文件写入）
            all_chunks = db.session.query(Chunk, Document).join(Document, Chunk.document_id == Document.id).all()
            bm25_docs = []
            for chunk_obj, doc_obj in all_chunks:
                bm25_docs.append(
                    LCDocument(page_content=chunk_obj.content, metadata={"user_id": doc_obj.user_id or "public"}))
            bm25_retriever = BM25Retriever.from_documents(bm25_docs) if bm25_docs else None

            # 锁内仅做文件原子写入
            with FileLock(lock_path, timeout=120):
                if os.path.exists(index_path) and os.path.exists(os.path.join(index_path, "index.faiss")):
                    vector_store = FAISS.load_local(index_path, embeddings_model, allow_dangerous_deserialization=True)
                    vector_store.add_documents(lc_documents)
                else:
                    vector_store = FAISS.from_documents(lc_documents, embeddings_model)

                vector_store.save_local(index_path)
                from app.shared.index_utils import invalidate_faiss_cache
                invalidate_faiss_cache()
                notify_progress(doc_id_str, 95)

                if bm25_retriever:
                    with open(os.path.join(index_path, "bm25_index.pkl"), "wb") as f:
                        pickle.dump(bm25_retriever, f)
        finally:
            embeddings_model.progress_callback = None

        doc.status = DocStatus.READY
        db.session.commit()

        notify_frontend(doc_id_str, "READY")
        logger.info(f"文档处理完成: {doc.title}")
        return f"Success: {doc.title}"

    except Exception as e:
        error_msg = str(e)
        current_attempt = self.request.retries + 1
        max_attempts = self.max_retries + 1
        logger.error(f"文档处理失败: {doc.title} | 错误: {error_msg} | 尝试: {current_attempt}/{max_attempts}")
        db.session.rollback()

        if "poppler" in error_msg.lower():
            logger.error(f"文档处理失败: {doc.title} | 环境缺失，放弃重试")
            doc = Document.query.get(doc_id_str)
            if doc:
                doc.status = DocStatus.FAILED
                db.session.commit()
                notify_frontend(doc_id_str, "FAILED")
            return f"Failed: {error_msg}"

        if self.request.retries >= self.max_retries:
            logger.error(f"文档处理失败: {doc.title} | 已达最大重试次数")
            doc = Document.query.get(doc_id_str)
            if doc:
                doc.status = DocStatus.FAILED
                db.session.commit()
                notify_frontend(doc_id_str, "FAILED")
            raise e

        logger.info(f"文档处理重试: {doc.title} | 第 {current_attempt + 1} 次")
        raise self.retry(exc=e, countdown=5)