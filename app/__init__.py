
from flask import Flask
from app.config import config_map
from app.extensions import db
from app.tasks.celery_app import celery_ext
from flask_cors import CORS

def create_app(config_name='default'):
    """Flask 应用工厂函数"""
    app = Flask(__name__)
    # 允许跨域请求
    CORS(app)

    # 加载配置
    app.config.from_object(config_map[config_name])

    # 初始化扩展
    db.init_app(app)

    # 配置 Celery 使其与 Flask 上下文关联
    init_celery(app, celery_ext)

    # 注册蓝图 (Blueprints)
    from app.api.v1_docs import bp as docs_bp
    app.register_blueprint(docs_bp, url_prefix='/api/v1/docs')

    from app.api.v1_chat import bp as chat_bp
    app.register_blueprint(chat_bp, url_prefix='/api/v1/chat')

    from app.api.v1_admin import bp as admin_bp
    app.register_blueprint(admin_bp, url_prefix='/api/v1/admin')

    from app.api.v1_auth import bp as auth_bp
    app.register_blueprint(auth_bp, url_prefix='/api/v1/auth')

    # 初始化 JWT
    from flask_jwt_extended import JWTManager
    import os
    app.config['JWT_SECRET_KEY'] = os.environ.get('JWT_SECRET_KEY', 'fallback-secret')
    JWTManager(app)

    # 测试路由
    @app.route('/health')
    def health_check():
        return {"status": "ok", "service": "Legal RAG Platform"}

    return app


def init_celery(app, celery):
    """将 Celery 与 Flask app 上下文绑定"""
    # 显式指定小写的配置键，完美兼容 Celery 5+
    celery.conf.broker_url = app.config.get('CELERY_BROKER_URL', 'redis://:123456@localhost:6379/0')
    celery.conf.result_backend = app.config.get('CELERY_RESULT_BACKEND', 'redis://:123456@localhost:6379/0')

    # 更新其他配置
    celery.conf.update(app.config)

    class ContextTask(celery.Task):
        def __call__(self, *args, **kwargs):
            # 确保每个 Celery 任务都在 Flask 应用上下文中执行
            with app.app_context():
                return self.run(*args, **kwargs)

    celery.Task = ContextTask