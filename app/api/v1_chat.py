import os
import dashscope
from http import HTTPStatus
import logging
import pickle
from flask import Blueprint, request, jsonify
from flask_jwt_extended import jwt_required, get_jwt_identity


from app.extensions import db, limiter
from app.models.core import Conversation, Message, MessageRole, User, Document
from app.tasks.celery_app import celery_ext

logger = logging.getLogger(__name__)
bp = Blueprint('chat', __name__)


def parse_dashscope_content(content) -> str:
    """兼容处理 DashScope 返回的 list 或 str 格式"""
    if isinstance(content, list):
        return "".join([item.get('text', '') for item in content if isinstance(item, dict) and 'text' in item])
    return str(content) if content else ""


@bp.route('/sessions', methods=['GET'])
@jwt_required()
def get_user_sessions():
    user_id = get_jwt_identity()
    module_name = request.args.get('module', 'chat')
    sessions = Conversation.query.filter_by(user_id=user_id, module=module_name).order_by(
        Conversation.updated_at.desc()).all()
    results = [{"id": str(s.id), "topic": s.topic or "新会话", "updated_at": s.updated_at.isoformat()} for s in
               sessions]
    return jsonify({"code": 200, "data": results})


@bp.route('/sessions', methods=['POST'])
@jwt_required()
def create_session():
    user_id = get_jwt_identity()
    data = request.json or {}
    module_name = data.get('module', 'chat')
    topic = data.get('topic', '新会话')

    new_conv = Conversation(user_id=user_id, topic=topic, module=module_name)
    db.session.add(new_conv)
    db.session.commit()
    return jsonify({"code": 200, "data": {"session_id": str(new_conv.id)}})


def generate_smart_topic(question: str) -> str:
    dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")
    system_prompt = "你是一个标题提取器。请根据用户的提问，总结一个4到8个字的精简标题，不要使用任何标点符号。"
    messages = [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': question}]
    try:
        response = dashscope.Generation.call(
            model='qwen-turbo',
            messages=messages,
            max_tokens=15
        )
        if response.status_code == HTTPStatus.OK:
            raw_content = response.output.choices[0]['message']['content']
            return parse_dashscope_content(raw_content).strip()
    except Exception:
        pass
    return question[:15] + "..."


def _notify_chat_result(user_id, session_id, data):
    """通过 SocketIO 推送聊天结果（广播，客户端按 session_id 过滤）"""
    from app.shared.socket_emitter import get_emitter
    get_emitter().emit('chat_response', {
        'session_id': str(session_id),
        'user_id': user_id,
        **data
    })


@celery_ext.task(bind=True, max_retries=1, time_limit=180, soft_time_limit=150)
def process_chat_task(self, session_id_str, user_id, question, is_deep_think, module):
    """异步处理聊天：RAG 检索 + LLM 生成"""
    try:
        conv = Conversation.query.get(session_id_str)
        if not conv:
            _notify_chat_result(user_id, session_id_str, {"code": 404, "message": "会话不存在"})
            return

        is_research_module = (module == 'research')
        is_contract_module = (module == 'contract')

        # 历史记录截断
        past_messages = Message.query.filter_by(conversation_id=session_id_str).order_by(Message.created_at.asc()).all()
        MAX_HISTORY_CHARS = 3000
        recent_history, current_chars = [], 0
        for msg in reversed(past_messages[:-1] if len(past_messages) > 0 else []):
            if current_chars + len(msg.content) <= MAX_HISTORY_CHARS:
                recent_history.insert(0, msg)
                current_chars += len(msg.content)
            else:
                break
        chat_history_str = "\n".join([f"{m.role.value}: {m.content}" for m in recent_history])

        # 异步生成对话标题（仅首次提问时）
        if not conv.topic or conv.topic in ["新法律咨询", "新会话"]:
            conv.topic = generate_smart_topic(question)
            db.session.commit()

        retrieved_docs = []
        needs_retrieval = is_research_module or is_deep_think

        if needs_retrieval:
            if is_research_module:
                search_query = question
                k_faiss, k_bm25 = 10, 30
            else:
                search_query = question
                k_faiss, k_bm25 = 5, 20

            index_path = "legal_rag_faiss_index"

            def _filter_docs(docs, limit):
                """过滤：仅保留权限匹配且文档仍存在的切片"""
                visible = [d for d in docs if d.metadata.get("user_id") in ["public", user_id]]
                # 检查文档是否仍存在于数据库（排除已删除文档的残留向量）
                doc_ids = {d.metadata.get("doc_id") for d in visible if d.metadata.get("doc_id")}
                if doc_ids:
                    existing = {str(r[0]) for r in db.session.query(Document.id).filter(Document.id.in_(doc_ids)).all()}
                    visible = [d for d in visible if d.metadata.get("doc_id") not in doc_ids or d.metadata.get("doc_id") in existing]
                return visible[:limit]

            try:
                from app.shared.index_utils import load_faiss_index
                vector_store = load_faiss_index()
                if vector_store is not None:
                    raw_faiss_docs = vector_store.similarity_search(search_query, k=k_faiss * 3)
                    faiss_docs = _filter_docs(raw_faiss_docs, k_faiss)
                else:
                    faiss_docs = []
            except Exception as e:
                logger.error(f"FAISS 检索发生异常: {str(e)}")
                faiss_docs = []

            bm25_docs = []
            try:
                if os.path.exists(os.path.join(index_path, "bm25_index.pkl")):
                    with open(os.path.join(index_path, "bm25_index.pkl"), "rb") as f:
                        bm25_retriever = pickle.load(f)
                        bm25_retriever.k = k_bm25
                        raw_bm25_docs = bm25_retriever.invoke(search_query)
                        bm25_docs = _filter_docs(raw_bm25_docs, k_faiss)
            except Exception as e:
                logger.error(f"BM25 检索发生异常: {str(e)}")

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
            retrieved_docs = [item["doc"] for item in sorted_docs[:k_faiss]]

        # 动态构建提示词
        if is_research_module:
            law_docs = [d for d in retrieved_docs if d.metadata.get("doc_type") != "CASE_STUDY"]
            case_docs = [d for d in retrieved_docs if d.metadata.get("doc_type") == "CASE_STUDY"]
            context_law = "\n".join([f"法规片段{i + 1}: {d.page_content}" for i, d in enumerate(law_docs)])
            context_case = "\n".join([f"案例片段{i + 1}: {d.page_content}" for i, d in enumerate(case_docs)])

            system_prompt = """你是一位顶级的中国法律研究专家。
请根据用户的问题，结合提供的【法规库检索结果】和【案例库检索结果】，撰写一份专业的法律研究报告。
撰写要求：
1. 【核心分析】：围绕问题核心展开深度分析。必须将检索到的法条和案例内容作为"论据素材"，自然连贯地融入分析中。
2. 【兜底补充】：如果没有匹配的资料，直接凭借你的专业储备进行补充。
3. 控制在2000字以内，精炼表达。
【免责声明】：AI生成的法律建议仅供参考，具体案件请咨询专业律师。
"""
            user_content = f"【历史对话】\n{chat_history_str if chat_history_str else '无'}\n\n【法规库检索结果】\n{context_law}\n\n【案例库检索结果】\n{context_case}\n\n【用户提问】\n{question}"

        elif is_contract_module:
            system_prompt = """你是一位顶级的中国法律合同起草专家。
            请严格根据用户在Prompt中提供的信息（合同名称、风格偏好、主体身份、详细要求，以及参考模板等），起草一份专业、严谨、条款完备的合同。

            撰写要求：
            1. 必须使用标准的合同结构（标题、首部、正文条款、尾部签署）。
            2. 必须使用Markdown格式排版。
            3. 严格遵循用户选择的【合同风格】。
            4. 如果用户提供了【参考模板内容】，务必吸收模板中的有效结构和专业术语。
            5. 结尾附上："【温馨提示】：AI生成的合同文书仅供参考，正式签署前建议由专业律师进行合规审查"。
            """
            user_content = f"【历史对话】\n{chat_history_str if chat_history_str else '无'}\n\n【用户给定的合同起草参数】：\n{question}"

        elif is_deep_think:
            context_text = "\n".join([f"资料片段{i + 1}: {d.page_content}" for i, d in enumerate(retrieved_docs)])
            system_prompt = """你是一位顶级的中国智能法律顾问。
            当前处于"深度思考"模式。请基于【参考资料】给出专业、严谨的解答。如果参考资料不足，请明确说明并结合通用法律知识补充解答。
            结尾免责声明："AI生成的法律建议仅供参考，具体案件请咨询专业律师"。
            """
            user_content = f"【历史对话】\n{chat_history_str if chat_history_str else '无'}\n\n【参考资料】\n{context_text}\n\n【用户提问】\n{question}"

        else:
            system_prompt = """你是一位亲切专业的中国智能法律顾问。
            请直接结合你的通用法律知识，给出友好、专业的解答。
            结尾附上："【温馨提示】：AI生成的法律建议仅供参考"。
            """
            user_content = f"【历史对话】\n{chat_history_str if chat_history_str else '无'}\n\n【用户提问】\n{question}"

        dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")
        import time as _time
        llm_start = _time.time()
        logger.info(f"LLM 调用开始: user_id={user_id}, module={module}")

        max_tokens = 4000 if (is_research_module or is_contract_module) else 2000
        response = dashscope.MultiModalConversation.call(
            model='qwen3.6-plus-2026-04-02',
            messages=[{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': user_content}],
            temperature=0.1 if (needs_retrieval or is_contract_module) else 0.7,
            result_format='message',
            max_tokens=max_tokens
        )

        logger.info(f"LLM 调用完成: user_id={user_id}, module={module}, 耗时={_time.time() - llm_start:.1f}s")

        if response.status_code == HTTPStatus.OK:
            raw_content = response.output.choices[0]['message']['content']
            answer_text = parse_dashscope_content(raw_content)

            citations = [{"content": d.page_content[:100]} for d in retrieved_docs] if (needs_retrieval and retrieved_docs) else []

            assistant_msg = Message(
                conversation_id=session_id_str,
                role=MessageRole.ASSISTANT,
                content=answer_text,
                citations=citations
            )
            db.session.add(assistant_msg)
            db.session.commit()

            _notify_chat_result(user_id, session_id_str, {
                "code": 200,
                "data": {"answer": answer_text, "topic": conv.topic, "citations": citations}
            })
        else:
            _notify_chat_result(user_id, session_id_str, {
                "code": 500,
                "message": f"大模型服务错误: {response.message}"
            })

    except Exception as e:
        logger.exception("Chat task 发生异常:")
        _notify_chat_result(user_id, session_id_str, {
            "code": 500,
            "message": "系统内部发生错误"
        })


@bp.route('/<uuid:session_id>', methods=['POST'])
@jwt_required()
@limiter.limit("30 per minute")
def chat_with_rag(session_id):
    user_id = get_jwt_identity()
    conv = Conversation.query.filter_by(id=session_id, user_id=user_id).first()
    if not conv:
        return jsonify({"code": 403, "message": "无权访问此会话"}), 403

    data = request.json
    question = data.get('question')
    is_deep_think = data.get('deep_think', False)
    is_contract_module = (conv.module == 'contract')

    user_msg = Message(conversation_id=session_id, role=MessageRole.USER, content=question)
    db.session.add(user_msg)
    db.session.commit()

    # 提交异步任务，立即返回（标题生成移到 worker 中异步完成）
    process_chat_task.delay(
        str(session_id), user_id, question, is_deep_think, conv.module
    )

    logger.info(f"用户提问: user_id={user_id}, session={session_id}, module={conv.module}, 问题={question[:50]}...")
    return jsonify({"code": 200, "data": {"status": "processing", "topic": conv.topic or "新会话"}})


@bp.route('/<uuid:session_id>/history', methods=['GET'])
@jwt_required()
def get_session_history(session_id):
    user_id = get_jwt_identity()
    if not Conversation.query.filter_by(id=session_id, user_id=user_id).first():
        return jsonify({"code": 403, "message": "无权访问"}), 403
    msgs = Message.query.filter_by(conversation_id=session_id).order_by(Message.created_at.asc()).all()
    return jsonify({"code": 200, "data": {"messages": [{"role": m.role.value, "content": m.content, "citations": m.citations or []} for m in msgs]}})


@bp.route('/sessions/<uuid:session_id>', methods=['DELETE'])
@jwt_required()
def delete_session(session_id):
    user_id = get_jwt_identity()
    conv = Conversation.query.filter_by(id=session_id, user_id=user_id).first()
    if not conv: return jsonify({"code": 403, "message": "无权操作或会话不存在"}), 403
    Message.query.filter_by(conversation_id=session_id).delete()
    db.session.delete(conv)
    db.session.commit()
    logger.info(f"删除会话: user_id={user_id}, session={session_id}, topic={conv.topic}")
    return '', 204
