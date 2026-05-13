
import os
import logging
from datetime import datetime
from flask import Blueprint, request, jsonify, send_file
import uuid
from flask_jwt_extended import jwt_required, get_jwt_identity
from app.extensions import db, limiter
from app.models.core import Document, DocType, Chunk, User
from app.tasks.ingest_tasks import process_document_task

logger = logging.getLogger(__name__)
bp = Blueprint('docs', __name__)

UPLOAD_FOLDER = os.path.join(os.getcwd(), 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


@bp.route('/upload', methods=['POST'])
@jwt_required()
@limiter.limit("20 per hour")
def upload_document():
    user_id = get_jwt_identity()
    user = User.query.get(user_id)
    is_admin = (user.username == 'admin')

    file = request.files.get('file')
    if not file:
        return jsonify({"code": 400, "message": "No file part"}), 400

    doc_type_str = request.form.get('doc_type', 'LAW_REGULATION')

    if doc_type_str == 'CASE_STUDY' and not is_admin:
        return jsonify({"code": 403, "message": "权限不足：仅管理员可向案例库入库案例"}), 403

    try:
        doc_type_enum = DocType(doc_type_str)
    except ValueError:
        doc_type_enum = DocType.LAW_REGULATION

    # 直接提取原始的中文文件名和后缀
    original_filename = file.filename
    base_name, ext = os.path.splitext(original_filename)

    target_user_id = "public" if is_admin else user_id

    # 处理同名文件冲突（用于数据库记录和前端展示的 Title）
    title = original_filename
    while Document.query.filter_by(title=title, user_id=target_user_id).first():
        timestamp_str = datetime.now().strftime("%H%M%S")
        title = f"{base_name}_{timestamp_str}{ext}"

    # 物理文件保存使用纯粹的 UUID，彻底解耦文件名与操作系统
    # 无论用户传什么奇葩名字的文件，存在硬盘上的名字永远是安全的
    safe_save_filename = f"{uuid.uuid4().hex}{ext.lower()}"
    save_path = os.path.join(UPLOAD_FOLDER, safe_save_filename)
    file.save(save_path)

    doc = Document(
        title=title,  # 数据库存真实的中文名（给用户看）
        file_url=save_path,  # 路径存 UUID 安全名称（给 Celery 解析用）
        doc_type=doc_type_enum,
        user_id=target_user_id
    )
    db.session.add(doc)
    db.session.commit()

    process_document_task.delay(str(doc.id))

    logger.info(f"文档上传成功: user={user.username}({user_id}), 文件={title}, doc_id={doc.id}")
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

    # 批量获取上传者信息（避免 N+1 查询）
    user_ids = {doc.user_id for doc in pagination.items if doc.user_id and doc.user_id != 'public'}
    users_map = {}
    if user_ids:
        users = User.query.filter(User.id.in_(user_ids)).all()
        users_map = {str(u.id): u.username for u in users}

    results = []
    for doc in pagination.items:
        uploader_name = "系统管理员"
        if doc.user_id != 'public':
            uploader_name = users_map.get(doc.user_id, "未知用户")

        results.append({
            "doc_id": str(doc.id),
            "title": doc.title,
            "status": doc.status.value if hasattr(doc.status, 'value') else doc.status,
            "is_public": doc.user_id == 'public',
            "uploader_name": uploader_name,
            "doc_type": doc.doc_type.value if hasattr(doc.doc_type, 'value') else doc.doc_type,  # 传给前端分类展示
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
    logger.info(f"文档删除: user_id={user_id}, doc_id={doc_id}, title={doc.title}")

    return '', 204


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

    if is_admin and doc.user_id != 'public':
        return jsonify({"code": 403, "message": "管理员只能修改系统公共知识库的文件名"}), 403
    if not is_admin and doc.user_id != user_id:
        return jsonify({"code": 403, "message": "无权修改他人的专属文档"}), 403

    target_user_id = 'public' if is_admin else user_id
    existing_doc = Document.query.filter_by(title=new_title, user_id=target_user_id).first()
    if existing_doc and existing_doc.id != doc.id:
        return jsonify({"code": 400, "message": "该文件名已存在，请换一个名称"}), 400

    old_title = doc.title
    doc.title = new_title
    db.session.commit()
    logger.info(f"文档重命名: user_id={user_id}, doc_id={doc_id}, '{old_title}' -> '{new_title}'")
    return jsonify({"code": 200, "message": "修改成功"})


@bp.route('/extract_text', methods=['POST'])
@jwt_required()
def extract_template_text():
    """智能解析各类合同模板（PDF/Word/图片），仅提取文本，不入库"""
    file = request.files.get('file')
    if not file:
        return jsonify({"code": 400, "message": "未上传文件"}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    allowed_exts = ['.pdf', '.doc', '.docx', '.png', '.jpg', '.jpeg']
    if ext not in allowed_exts:
        return jsonify({"code": 400, "message": f"不支持的文件格式，仅支持 {','.join(allowed_exts)}"}), 400

    import uuid
    # 存入临时安全文件，防止中文名乱码
    temp_filename = f"temp_extract_{uuid.uuid4().hex}{ext}"
    temp_path = os.path.join(UPLOAD_FOLDER, temp_filename)
    file.save(temp_path)

    extracted_text = ""
    try:
        # 灵活解析 Word
        if ext in ['.doc', '.docx']:
            try:
                import docx
                doc = docx.Document(temp_path)
                extracted_text = "\n".join([p.text for p in doc.paragraphs])
            except ImportError:
                from langchain_community.document_loaders import Docx2txtLoader
                extracted_text = "\n".join([d.page_content for d in Docx2txtLoader(temp_path).load()])

        # 灵活解析 PDF
        elif ext == '.pdf':
            try:
                import fitz  # 优先尝试 PyMuPDF
                with fitz.open(temp_path) as doc:
                    extracted_text = "\n".join([page.get_text() for page in doc])
            except ImportError:
                from langchain_community.document_loaders import PyPDFLoader
                extracted_text = "\n".join([d.page_content for d in PyPDFLoader(temp_path).load()])

        # 灵活解析图片 (调用 DashScope 的多模态视觉大模型进行智能 OCR)
        elif ext in ['.png', '.jpg', '.jpeg']:
            import dashscope
            dashscope.api_key = os.environ.get("DASHSCOPE_API_KEY")
            messages = [{
                "role": "user",
                "content": [
                    {"image": f"file://{temp_path}"},
                    {
                        "text": "你是一个高精度的法律文本OCR工具。请提取这张合同图片中的所有文字，保持原有的段落排版，直接输出文字内容，绝对不要输出任何其他的解释性话语。"}
                ]
            }]
            # 调用专门看图的模型
            response = dashscope.MultiModalConversation.call(
                model='qwen3.6-plus-2026-04-02',
                messages=messages
            )
            if response.status_code == 200:
                content_list = response.output.choices[0].message.content
                extracted_text = "".join([c.get('text', '') for c in content_list if 'text' in c])
            else:
                raise Exception(f"视觉大模型识别失败: {response.message}")

        if not extracted_text.strip():
            raise Exception("提取到的文本为空，可能是纯扫描版图片PDF且无法直接读取。")

        return jsonify({"code": 200, "data": {"text": extracted_text}})

    except Exception as e:
        logger.error(f"提取合同模板异常: {e}")
        return jsonify({"code": 500, "message": f"文件解析失败: {str(e)}"}), 500
    finally:
        # 无论解析成功还是失败，必须立刻从硬盘销毁临时文件，保持系统纯净
        if os.path.exists(temp_path):
            os.remove(temp_path)


@bp.route('/export_word', methods=['POST'])
@jwt_required()
def export_word():
    """将 Markdown 内容转换为 .docx 文件下载"""
    data = request.json
    content = data.get('content', '')
    title = data.get('title', '文档')

    if not content.strip():
        return jsonify({"code": 400, "message": "内容不能为空"}), 400

    try:
        from app.shared.export_utils import markdown_to_docx
        buf = markdown_to_docx(content, title)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"{title}.docx",
            mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        )
    except Exception as e:
        logger.error(f"导出Word失败: {e}")
        return jsonify({"code": 500, "message": f"导出失败: {str(e)}"}), 500