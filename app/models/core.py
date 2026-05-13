
import uuid
from enum import Enum as PyEnum
from sqlalchemy import Column, String, Text, Integer, ForeignKey, Enum
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import relationship
from app.extensions import db

# 枚举类型定义 (Enums)
class DocType(str, PyEnum):
    """文档类型枚举"""
    LAW_REGULATION = "LAW_REGULATION"  # 法律法规
    CASE_STUDY = "CASE_STUDY"  # 案例分析
    CONTRACT = "CONTRACT"  # 合同文书

class DocStatus(str, PyEnum):
    """文档处理状态枚举"""
    UPLOADED = "UPLOADED"  # 已上传，等待处理
    PARSING = "PARSING"  # 正在解析 (提取文本、OCR)
    EMBEDDING = "EMBEDDING"  # 正在向量化
    READY = "READY"  # 处理完成，可供检索
    FAILED = "FAILED"  # 处理失败

class MessageRole(str, PyEnum):
    """消息角色枚举"""
    USER = "user"  # 用户提问
    ASSISTANT = "assistant"  # 大模型回答

# 基础模型 (BaseModel)
class BaseModel(db.Model):
    """所有模型的抽象基类，提供统一的 UUID 主键和时间戳"""
    __abstract__ = True

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # 使用 db.func.now()，完全不需要导入 datetime 模块！
    created_at = db.Column(db.DateTime, default=db.func.now())
    updated_at = db.Column(db.DateTime, default=db.func.now(), onupdate=db.func.now())

#核心业务模型 (Core Models)
class User(BaseModel):
    """用户表 (对应架构层面的 Core API 权限管理)"""
    __tablename__ = 'users'

    username = Column(String(50), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    is_active = Column(db.Boolean, default=True)

    # 关系映射
    conversations = relationship('Conversation', backref='user', lazy='dynamic')

class Document(BaseModel):
    """法律文书表"""
    __tablename__ = 'documents'

    title = Column(String(255), nullable=False)  # 文件名
    file_url = Column(String(512), nullable=False)  # MinIO 路径
    doc_type = Column(Enum(DocType), nullable=False)  # 文档类型
    status = Column(Enum(DocStatus), default=DocStatus.UPLOADED, nullable=False)  # 处理状态

    # 记录上传者身份
    # 如果值为 "public"，代表是系统管理员上传的全局知识库
    user_id = db.Column(db.String(36), nullable=True)

    # 关系映射：级联删除关联的切片
    chunks = relationship('Chunk', backref='document', cascade='all, delete-orphan', lazy=True)

class Chunk(BaseModel):
    """知识切片表 (核心表，用于溯源和向量库映射)"""
    __tablename__ = 'chunks'

    document_id = Column(UUID(as_uuid=True), ForeignKey('documents.id'), nullable=False)  # 关联文档
    content = Column(Text, nullable=False)  # 文本内容

    # 对应 Milvus/FAISS 向量库的主键 ID
    vector_id = Column(String(128), index=True, nullable=True)  # 对应向量库的主键 ID

    # 溯源信息
    page_no = Column(Integer, nullable=True)  # 页码 (用于PDF溯源)
    article_code = Column(String(100), nullable=True)  # 条款号 (如"《劳动法》第四十六条")

    # 额外元数据，便于在 PostgresQL 中进行标量预过滤
    meta_info = Column(JSONB, default=dict)

class Conversation(BaseModel):
    """多轮会话表"""
    __tablename__ = 'conversations'

    user_id = Column(UUID(as_uuid=True), ForeignKey('users.id'), nullable=False)
    topic = Column(String(255), nullable=True)

    # 记录该会话属于哪个功能模块 (默认为 'chat')
    module = Column(String(50), default='chat', nullable=False)

    messages = relationship('Message', backref='conversation', order_by='Message.created_at.asc()',
                            cascade='all, delete-orphan')

class Message(BaseModel):
    """消息表"""
    __tablename__ = 'messages'

    conversation_id = Column(UUID(as_uuid=True), ForeignKey('conversations.id'), nullable=False)  # 关联会话
    role = Column(Enum(MessageRole), nullable=False)  # user 或 assistant
    content = Column(Text, nullable=False)  # 消息内容

    # 存储引用的 Chunk ID 列表及摘要，用于前端"点击跳转"和高亮显示
    # 使用 JSONB 可以灵活存储一个对象数组，例如:
    # [{"chunk_id": "...", "source_doc": "...", "article_code": "..."}]
    citations = Column(JSONB, default=list)  # JSON 格式存储引用的 Chunk ID 列表