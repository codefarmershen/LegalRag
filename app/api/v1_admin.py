
import logging
from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required, get_jwt_identity
from werkzeug.security import generate_password_hash
from app.extensions import db

from app.models.core import Document, Chunk, Message, Conversation, MessageRole, User

logger = logging.getLogger(__name__)

bp = Blueprint('admin', __name__)

def is_current_user_admin():
    """灵活的管理员判定逻辑"""
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    return user and user.username == 'admin'

@bp.route('/stats', methods=['GET'])
@jwt_required()
def get_stats():
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    is_admin = (user and user.username == 'admin')

    total_users = 0

    if is_admin:
        # 管理员视角：掌控全局，查看整个系统的所有数据
        total_docs = Document.query.count()
        total_chunks = Chunk.query.count()
        total_queries = Message.query.filter_by(role=MessageRole.USER).count()
        total_users = User.query.count()  # 新增：供管理台概览使用
    else:
        # 普通用户视角：严格隔离，只能看自己权限内的数据
        total_docs = Document.query.filter(
            db.or_(Document.user_id == 'public', Document.user_id == user_id)
        ).count()

        total_chunks = db.session.query(Chunk).join(Document).filter(
            db.or_(Document.user_id == 'public', Document.user_id == user_id)
        ).count()

        total_queries = db.session.query(Message).join(Conversation).filter(
            Conversation.user_id == user_id,
            Message.role == MessageRole.USER
        ).count()

    return jsonify({
        "code": 200,
        "data": {
            "total_documents": total_docs,
            "total_chunks": total_chunks,
            "total_queries": total_queries,
            "total_users": total_users
        }
    })


@bp.route('/users', methods=['GET'])
@jwt_required()
def list_users():
    """获取全量用户列表 - 供管理后台使用"""
    if not is_current_user_admin():
        return jsonify({"code": 403, "message": "权限不足"}), 403

    users = User.query.order_by(User.created_at.desc()).all()
    return jsonify({
        "code": 200,
        "data": [{
            "id": str(u.id),
            "username": u.username,
            "is_active": u.is_active,
            "created_at": u.created_at.isoformat()
        } for u in users]
    })


@bp.route('/users/<uuid:user_id>/toggle', methods=['POST'])
@jwt_required()
def toggle_user_status(user_id):
    """灵活切换用户状态（封禁/解封）"""
    if not is_current_user_admin():
        return jsonify({"code": 403, "message": "权限不足"}), 403

    user = User.query.get(user_id)
    if not user:
        return jsonify({"code": 404, "message": "用户不存在"}), 404

    if user.username == 'admin':
        return jsonify({"code": 400, "message": "不可封禁超级管理员账号"}), 400

    user.is_active = not user.is_active
    db.session.commit()

    admin_id = get_jwt_identity()
    status_str = "活跃" if user.is_active else "封禁"
    logger.info(f"管理员操作: user_id={admin_id}, 切换用户 {user.username}({user_id}) 状态为{status_str}")
    return jsonify({"code": 200, "message": f"用户已切换为{status_str}状态"})


@bp.route('/users/<uuid:user_id>/reset_password', methods=['POST'])
@jwt_required()
def reset_user_password(user_id):
    """管理员重置指定用户的密码（用于处理 mock_sms_login 遗留账号）"""
    if not is_current_user_admin():
        return jsonify({"code": 403, "message": "权限不足"}), 403

    user = User.query.get(user_id)
    if not user:
        return jsonify({"code": 404, "message": "用户不存在"}), 404

    data = request.json or {}
    new_password = data.get('new_password')
    if not new_password or len(new_password) < 6:
        return jsonify({"code": 400, "message": "新密码不能为空且长度不能少于6位"}), 400

    user.password_hash = generate_password_hash(new_password)
    db.session.commit()

    admin_id = get_jwt_identity()
    logger.info(f"管理员操作: user_id={admin_id}, 重置用户 {user.username}({user_id}) 的密码")
    return jsonify({"code": 200, "message": f"用户 {user.username} 的密码已重置成功"})