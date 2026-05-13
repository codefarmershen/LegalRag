
import os
import logging
import dashscope
from http import HTTPStatus
from langchain_core.embeddings import Embeddings

logger = logging.getLogger(__name__)


class NativeDashScopeEmbeddings(Embeddings):
    def __init__(self, model_name):
        self.model_name = model_name
        self.progress_callback = None
        dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")

    def embed_documents(self, texts):
        embeddings = []
        batch_size = 10
        total_batches = (len(texts) + batch_size - 1) // batch_size
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            batch_no = i // batch_size + 1
            logger.info(f"向量化进度: 批次 {batch_no}/{total_batches} ({len(batch)} 条)")
            resp = dashscope.TextEmbedding.call(
                model=self.model_name, input=batch,
                http_timeout=60
            )
            if resp.status_code == HTTPStatus.OK:
                batch_embs = sorted(resp.output['embeddings'], key=lambda x: x['text_index'])
                embeddings.extend([item['embedding'] for item in batch_embs])
            else:
                raise Exception(f"文档向量化失败: 状态码 {resp.status_code}, 响应: {resp}")
            if self.progress_callback:
                self.progress_callback(batch_no, total_batches)
        logger.info(f"向量化完成: 共 {len(embeddings)} 条")
        return embeddings

    def embed_query(self, text):
        resp = dashscope.TextEmbedding.call(model=self.model_name, input=text)
        if resp.status_code == HTTPStatus.OK:
            return resp.output['embeddings'][0]['embedding']
        else:
            raise Exception(f"提问向量化失败: 状态码 {resp.status_code}")


embeddings_model = NativeDashScopeEmbeddings(model_name="text-embedding-v4")
