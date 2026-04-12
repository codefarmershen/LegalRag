import os
import logging
from datetime import datetime
from flask import Blueprint, request, jsonify
from werkzeug.utils import secure_filename
from flask_jwt_extended import jwt_required, get_jwt_identity
from app.extensions import db
from app.models.core import Document, DocType, User
from app.tasks.ingest_tasks import process_document_task

logger = logging.getLogger(__name__)
bp = Blueprint('docs', __name__)

UPLOAD_FOLDER = os.path.join(os.getcwd(), 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

@bp.route('/upload', methods=['POST'])
@jwt_required()
def upload_document():
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    is_admin = (user.username == 'admin')

    file = request.files.get('file')
    if not file:
        return jsonify({"code": 400, "message": "No file part"}), 400

    original_filename = secure_filename(file.filename)
    target_user_id = "public" if is_admin else user_id

    # 同名文件防冲突逻辑
    filename = original_filename
    base_name, ext = os.path.splitext(original_filename)

    # 检查数据库中当前用户（或公共库）是否已经存在同名文件
    while Document.query.filter_by(title=filename, user_id=target_user_id).first():
        # 冲突解决策略：在原文件名后追加当前的时间戳 (如：20200528_153022.pdf)
        timestamp_str = datetime.now().strftime("%H%M%S")
        filename = f"{base_name}_{timestamp_str}{ext}"

    save_path = os.path.join(UPLOAD_FOLDER, filename)
    file.save(save_path)

    doc = Document(
        title=filename,
        file_url=save_path,
        doc_type=DocType.LAW_REGULATION,
        user_id=target_user_id
    )
    db.session.add(doc)
    db.session.commit()

    process_document_task.delay(str(doc.id))

    return jsonify({"code": 200, "message": "success", "data": {"doc_id": str(doc.id)}})

@bp.route('', methods=['GET'])
@jwt_required()
def get_documents():
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    is_admin = (user.username == 'admin')

    page = request.args.get('page', 1, type=int)
    page_size = request.args.get('page_size', 100, type=int)

    query = Document.query
    if not is_admin:
        query = query.filter(db.or_(Document.user_id == 'public', Document.user_id == user_id))

    pagination = query.order_by(Document.created_at.desc()).paginate(page=page, per_page=page_size, error_out=False)

    results = []
    for doc in pagination.items:
        # 获取上传者用户名
        uploader_name = "系统管理员"
        if doc.user_id != 'public':
            uploader = User.query.get(doc.user_id)
            uploader_name = uploader.username if uploader else "未知用户"

        results.append({
            "doc_id": str(doc.id),
            "title": doc.title,
            "status": doc.status.value if hasattr(doc.status, 'value') else doc.status,
            "is_public": doc.user_id == 'public',
            "uploader_name": uploader_name,  # 返回给前端
            "created_at": doc.created_at.isoformat() + "Z"
        })

    return jsonify({"code": 200, "data": {"total": pagination.total, "results": results}})

@bp.route('/<uuid:doc_id>', methods=['DELETE'])
@jwt_required()
def delete_document(doc_id):
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    is_admin = (user.username == 'admin')

    doc = Document.query.get(doc_id)
    if not doc:
        return jsonify({"code": 404, "message": "Document not found."}), 404

    # 删除权限校验
    if doc.user_id == 'public' and not is_admin:
        return jsonify({"code": 403, "message": "普通用户无权删除公共知识库"}), 403
    if doc.user_id != 'public' and doc.user_id != user_id and not is_admin:
        return jsonify({"code": 403, "message": "无权删除他人的私有文档"}), 403

    if os.path.exists(doc.file_url):
        try:
            os.remove(doc.file_url)
        except OSError:
            pass

    db.session.delete(doc)
    db.session.commit()
    return '', 204

# 修改文档名称接口
@bp.route('/<uuid:doc_id>', methods=['PUT'])
@jwt_required()
def rename_document(doc_id):
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    is_admin = (user.username == 'admin')

    data = request.json
    new_title = data.get('title')
    if not new_title:
        return jsonify({"code": 400, "message": "新文件名不能为空"}), 400

    doc = Document.query.get(doc_id)
    if not doc:
        return jsonify({"code": 404, "message": "文档不存在"}), 404

    # 严格的权限校验：谁上传的，谁才能改名
    if is_admin and doc.user_id != 'public':
        return jsonify({"code": 403, "message": "管理员只能修改系统公共知识库的文件名"}), 403
    if not is_admin and doc.user_id != user_id:
        return jsonify({"code": 403, "message": "无权修改他人的专属文档"}), 403

    # 防冲突校验：检查新名字是否在当前用户的库里已经存在了
    target_user_id = 'public' if is_admin else user_id
    existing_doc = Document.query.filter_by(title=new_title, user_id=target_user_id).first()
    if existing_doc and existing_doc.id != doc.id:
        return jsonify({"code": 400, "message": "该文件名已存在，请换一个名称"}), 400

    # 修改并保存
    doc.title = new_title
    db.session.commit()

    return jsonify({"code": 200, "message": "修改成功"})