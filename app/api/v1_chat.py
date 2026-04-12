import os
import dashscope
from http import HTTPStatus
import logging
import pickle
from flask import Blueprint, request, jsonify
from flask_jwt_extended import jwt_required, get_jwt_identity
from app.extensions import db
from app.models.core import Conversation, Message, MessageRole, User
from langchain_core.embeddings import Embeddings
from langchain_community.vectorstores import FAISS

logger = logging.getLogger(__name__)
bp = Blueprint('chat', __name__)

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

# 获取用户session
@bp.route('/sessions', methods=['GET'])
@jwt_required()
def get_user_sessions():
    user_id = get_jwt_identity()
    sessions = Conversation.query.filter_by(user_id=user_id).order_by(Conversation.updated_at.desc()).all()
    results = [{"id": str(s.id), "topic": s.topic or "新法律咨询", "updated_at": s.updated_at.isoformat()} for s in
               sessions]
    return jsonify({"code": 200, "data": results})

# 新建session
@bp.route('/sessions', methods=['POST'])
@jwt_required()
def create_session():
    user_id = get_jwt_identity()
    new_conv = Conversation(user_id=user_id, topic="新法律咨询")
    db.session.add(new_conv)
    db.session.commit()
    return jsonify({"code": 200, "data": {"session_id": str(new_conv.id)}})

# 智能识别意图
def analyze_intent(question: str) -> bool:
    dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")
    system_prompt = """你是一个高精度的意图识别引擎。
    请判断用户的输入是【日常闲聊】还是【法律咨询】。
    - 闲聊、问候、废话，回复数字 "0"。
    - 询问具体法律问题、合同、请求建议，回复数字 "1"。
    禁止输出任何其他文字，只能输出 "0" 或 "1"."""
    messages = [
        {'role': 'system', 'content': system_prompt},
        {'role': 'user', 'content': question}
    ]
    try:
        response = dashscope.Generation.call(
            model='qwen3-max-2026-01-23',
            messages=messages,
            result_format='message',
            max_tokens=2
        )
        if response.status_code == HTTPStatus.OK:
            return response.output.choices[0]['message']['content'].strip() == '1'
        return True
    except Exception as e:
        return True

# 智能生成标题
def generate_smart_topic(question: str) -> str:
    dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")
    system_prompt = "你是一个标题提取器。请根据用户的提问，总结一个4到8个字的精简标题，不要使用任何标点符号。"
    messages = [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': question}]
    try:
        response = dashscope.Generation.call(
            model='qwen3-max-2026-01-23',
            messages=messages,
            max_tokens=10)
        if response.status_code == HTTPStatus.OK:
            return response.output.choices[0]['message']['content'].strip()
    except Exception:
        pass
    return question[:15] + "..."


@bp.route('/<uuid:session_id>', methods=['POST'])
@jwt_required()
def chat_with_rag(session_id):
    user_id = get_jwt_identity()
    conv = Conversation.query.filter_by(id=session_id, user_id=user_id).first()
    if not conv:
        return jsonify({"code": 403, "message": "无权访问此会话"}), 403

    data = request.json
    question = data.get('question')

    user_msg = Message(conversation_id=session_id, role=MessageRole.USER, content=question)
    db.session.add(user_msg)

    if not conv.topic or conv.topic == "新法律咨询":
        conv.topic = generate_smart_topic(question)
        db.session.commit()

    past_messages = Message.query.filter_by(conversation_id=session_id).order_by(Message.created_at.asc()).all()
    MAX_HISTORY_CHARS = 3000
    recent_history = []
    current_chars = 0
    history_pool = past_messages[:-1] if len(past_messages) > 0 else []

    for msg in reversed(history_pool):
        msg_len = len(msg.content)
        if current_chars + msg_len <= MAX_HISTORY_CHARS:
            recent_history.insert(0, msg)
            current_chars += msg_len
        else:
            break

    chat_history_str = "\n".join([f"{m.role.value}: {m.content}" for m in recent_history])
    needs_rag = analyze_intent(question)
    context_text = ""
    retrieved_docs = []

    if needs_rag:
        index_path = "legal_rag_faiss_index"

        # FAISS 向量检索
        vector_store = FAISS.load_local(index_path, embeddings_model, allow_dangerous_deserialization=True)
        filter_func = lambda metadata: metadata.get("user_id") in ["public", user_id]
        faiss_docs = vector_store.similarity_search(question, k=5, filter=filter_func)

        # BM25 关键词检索
        bm25_docs = []
        try:
            with open(os.path.join(index_path, "bm25_index.pkl"), "rb") as f:
                bm25_retriever = pickle.load(f)
                bm25_retriever.k = 20  # 扩大基数
                raw_bm25_docs = bm25_retriever.invoke(question)
                # 手动数据隔离
                for d in raw_bm25_docs:
                    if d.metadata.get("user_id") in ["public", user_id]:
                        bm25_docs.append(d)
                        if len(bm25_docs) >= 5: break
        except Exception as e:
            logger.warning(f"BM25 索引未找到或加载失败: {e}")

        # RRF 融合重排
        merged_docs_dict = {}

        def add_to_merged(docs, weight):
            for rank, doc in enumerate(docs):
                content_hash = doc.page_content[:100]
                if content_hash not in merged_docs_dict:
                    merged_docs_dict[content_hash] = {"doc": doc, "score": 0.0}
                merged_docs_dict[content_hash]["score"] += weight * (1.0 / (rank + 60))

        add_to_merged(faiss_docs, weight=0.6)
        add_to_merged(bm25_docs, weight=0.4)

        sorted_docs = sorted(merged_docs_dict.values(), key=lambda x: x["score"], reverse=True)
        retrieved_docs = [item["doc"] for item in sorted_docs[:5]]

        context_text = "\n".join([f"片段{i + 1}: {d.page_content}" for i, d in enumerate(retrieved_docs)])

    system_prompt = """你是一位顶级的中国智能法律顾问，精通各项法律法规。
    交互原则：
    1. 【专业解答】：如果有参考资料，请严格基于资料给出专业、严谨的法律解答。
    2. 【兜底补充】：如果参考资料不足以解答，请结合你的专业储备进行补充。
    3. 【日常交互】：如果用户只是在闲聊，请以律师口吻礼貌回复，不需要强行提及法律条文。
    4. 【免责声明】：只要你给出了法律建议，结尾务必附上：“AI生成的法律建议仅供参考，具体案件请咨询专业律师”。
    """
    user_content = f"【历史对话】\n{chat_history_str if chat_history_str else '无'}\n\n"
    if context_text: user_content += f"【参考资料】\n{context_text}\n\n"
    user_content += f"【用户提问】\n{question}"

    messages = [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': user_content}]

    dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")
    try:
        response = dashscope.MultiModalConversation.call(
            model='qwen3.6-plus-2026-04-02',
            messages=messages,
            temperature=0.1,
            result_format='message')

        if response.status_code == HTTPStatus.OK:
            raw_answer = response.output.choices[0]['message']['content']
            answer_text = "".join([item.get('text', '') for item in raw_answer if
                                   isinstance(item, dict) and 'text' in item]) if isinstance(raw_answer,list) else raw_answer
            assistant_msg = Message(conversation_id=session_id, role=MessageRole.ASSISTANT, content=answer_text,
                                    citations=[{"content": d.page_content[:50]} for d in retrieved_docs])
            db.session.add(assistant_msg)
            db.session.commit()
            return jsonify({"code": 200, "data": {"answer": answer_text, "topic": conv.topic}})
        else:
            return jsonify({"code": 500, "message": "大模型服务错误"}), 500
    except Exception as e:
        logger.exception("Chat API 发生异常:")
        return jsonify({"code": 500, "message": "系统内部发生错误"}), 500

# 获取对话历史
@bp.route('/<uuid:session_id>/history', methods=['GET'])
@jwt_required()
def get_session_history(session_id):
    user_id = get_jwt_identity()
    if not Conversation.query.filter_by(id=session_id, user_id=user_id).first():
        return jsonify({"code": 403, "message": "无权访问"}), 403
    msgs = Message.query.filter_by(conversation_id=session_id).order_by(Message.created_at.asc()).all()
    return jsonify({"code": 200, "data": {"messages": [{"role": m.role.value, "content": m.content} for m in msgs]}})

# 删除session
@bp.route('/sessions/<uuid:session_id>', methods=['DELETE'])
@jwt_required()
def delete_session(session_id):
    user_id = get_jwt_identity()
    conv = Conversation.query.filter_by(id=session_id, user_id=user_id).first()
    if not conv: return jsonify({"code": 403, "message": "无权操作或会话不存在"}), 403
    Message.query.filter_by(conversation_id=session_id).delete()
    db.session.delete(conv)
    db.session.commit()
    return '', 204