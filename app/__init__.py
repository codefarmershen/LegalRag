
import os
import hmac
import hashlib
from flask import Flask, send_from_directory
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from app.config import config_map
from app.extensions import db, socketio, limiter
from app.tasks.celery_app import celery_ext
from app.logger import setup_logging


def create_app(config_name='default'):
    """Flask 应用工厂函数"""
    app = Flask(__name__)

    # 基础配置与跨域
    app.config.from_object(config_map[config_name])
    CORS(app)

    # 初始化日志系统
    logger = setup_logging(app)
    logger.info(f"应用启动中... 配置模式: {config_name}")

    # 初始化核心组件
    db.init_app(app)
    logger.info("数据库连接初始化完成")

    socketio.init_app(app)
    logger.info("WebSocket 初始化完成")

    limiter.init_app(app)
    logger.info("请求限流器初始化完成")

    init_celery(app, celery_ext)
    logger.info("Celery 异步任务初始化完成")

    # JWT 深度集成 — 密钥从 Config 类读取，不再硬编码
    jwt = JWTManager(app)
    logger.info("JWT 认证模块初始化完成")

    # 核心回调：每次被 @jwt_required 装饰的接口被访问时，都会执行此函数
    from app.models.core import User
    @jwt.user_lookup_loader
    def user_lookup_callback(_jwt_header, jwt_data):
        """
        根据 Token 中的 sub (user_id) 实时查询数据库。
        如果返回 None 或用户 is_active 为 False，系统将自动拦截并返回 401。
        """
        identity = jwt_data["sub"]
        user = User.query.filter_by(id=identity).one_or_none()

        if user and user.is_active:
            logger.debug(f"JWT 验证通过: user_id={identity}, username={user.username}")
            return user
        logger.warning(f"JWT 验证失败: user_id={identity}, 用户不存在或已被禁用")
        return None

    def _derive_user_key(user_id_str):
        """从主密钥 + 用户ID 确定性派生 per-user 密钥"""
        master = app.config['JWT_SECRET_KEY'].encode('utf-8')
        return hmac.new(master, user_id_str.encode('utf-8'), hashlib.sha256).hexdigest()

    @jwt.encode_key_loader
    def encode_key_callback(identity):
        """签发 token 时：用 per-user 派生密钥"""
        logger.debug(f"签发 Token: user_id={identity}, 使用 per-user 密钥")
        return _derive_user_key(identity)

    @jwt.decode_key_loader
    def decode_key_callback(jwt_header, jwt_payload):
        """验证 token 时：根据 header 版本号选择密钥"""
        kver = jwt_header.get('kver')
        if kver == 2:
            user_id = jwt_payload.get('sub')
            if user_id:
                logger.debug(f"验证 Token v2: user_id={user_id}, 使用 per-user 密钥")
                return _derive_user_key(user_id)
        logger.debug(f"验证旧版 Token: 使用全局密钥 (kver={kver})")
        if app.config.get('JWT_LEGACY_KEY_FALLBACK', True):
            return app.config['JWT_SECRET_KEY']
        return None

    # JWT 错误回调
    @jwt.expired_token_loader
    def expired_token_callback(jwt_header, jwt_payload):
        logger.warning(f"Token 已过期: user_id={jwt_payload.get('sub')}")
        return {"code": 401, "message": "Token 已过期，请重新登录"}, 401

    @jwt.invalid_token_loader
    def invalid_token_callback(error):
        logger.warning(f"无效 Token: {error}")
        return {"code": 401, "message": "无效的 Token"}, 401

    @jwt.unauthorized_loader
    def missing_token_callback(error):
        logger.warning(f"缺少 Token: {error}")
        return {"code": 401, "message": "请先登录"}, 401

    # 注册功能模块蓝图 (Blueprints)
    from app.api.v1_docs import bp as docs_bp
    app.register_blueprint(docs_bp, url_prefix='/api/v1/docs')
    logger.info("已注册蓝图: /api/v1/docs")

    from app.api.v1_chat import bp as chat_bp
    app.register_blueprint(chat_bp, url_prefix='/api/v1/chat')
    logger.info("已注册蓝图: /api/v1/chat")

    from app.api.v1_admin import bp as admin_bp
    app.register_blueprint(admin_bp, url_prefix='/api/v1/admin')
    logger.info("已注册蓝图: /api/v1/admin")

    from app.api.v1_auth import bp as auth_bp
    app.register_blueprint(auth_bp, url_prefix='/api/v1/auth')
    logger.info("已注册蓝图: /api/v1/auth")

    # 测试路由
    @app.route('/health')
    def health_check():
        return {"status": "ok", "service": "Legal RAG Platform"}

    # 前端页面路由
    static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)))

    @app.route('/')
    def serve_index():
        return send_from_directory(static_dir, 'index.html')

    @app.route('/login.html')
    def serve_login():
        return send_from_directory(static_dir, 'login.html')

    @app.route('/admin.html')
    def serve_admin():
        return send_from_directory(static_dir, 'admin.html')

    @app.route('/index.html')
    def serve_index_html():
        return send_from_directory(static_dir, 'index.html')

    logger.info("应用启动完成！")
    logger.info(f"前端入口: http://127.0.0.1:5000/login.html")
    logger.info(f"健康检查: http://127.0.0.1:5000/health")

    return app


def init_celery(app, celery):
    """将 Celery 与 Flask app 上下文绑定"""
    celery.conf.broker_url = app.config.get('broker_url')
    celery.conf.result_backend = app.config.get('result_backend')
    celery.conf.update(app.config)

    class ContextTask(celery.Task):
        def __call__(self, *args, **kwargs):
            with app.app_context():
                try:
                    return self.run(*args, **kwargs)
                finally:
                    db.session.remove()

    celery.Task = ContextTask