from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required, get_jwt_identity
from app.extensions import db

from app.models.core import Document, Chunk, Message, Conversation, MessageRole, User

bp = Blueprint('admin', __name__)


@bp.route('/stats', methods=['GET'])
@jwt_required()
def get_stats():
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    is_admin = (user.username == 'admin')

    if is_admin:
        # 管理员视角：掌控全局，查看整个系统的所有数据
        total_docs = Document.query.count()
        total_chunks = Chunk.query.count()
        # 统计所有的提问次数
        total_queries = Message.query.filter_by(role=MessageRole.USER).count()
    else:
        # 普通用户视角：严格隔离，只能看自己权限内的数据

        # 统计文档：公共知识库 + 自己上传的私有文档
        total_docs = Document.query.filter(
            db.or_(Document.user_id == 'public', Document.user_id == user_id)
        ).count()

        # 统计切片：通过连表查询(JOIN)，只统计属于上述两类文档的切片
        total_chunks = db.session.query(Chunk).join(Document).filter(
            db.or_(Document.user_id == 'public', Document.user_id == user_id)
        ).count()

        # 统计问答交互：通过 JOIN 会话表，严格过滤出仅属于当前用户的消息
        total_queries = db.session.query(Message).join(Conversation).filter(
            Conversation.user_id == user_id,  # 必须是当前用户的会话
            Message.role == MessageRole.USER  # 只计算用户的提问次数
        ).count()

    return jsonify({
        "code": 200,
        "data": {
            "total_documents": total_docs,
            "total_chunks": total_chunks,
            "total_queries": total_queries
        }
    })