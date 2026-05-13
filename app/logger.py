import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from flask import request, g
from flask_jwt_extended import get_jwt_identity
import time


def _get_user_tag():
    """从 JWT 中提取用户标识，返回 'user_id=xxx' 或 'anonymous'"""
    try:
        uid = get_jwt_identity()
        return f"user_id={uid}" if uid else "anonymous"
    except Exception:
        return "anonymous"


def setup_logging(app):
    """配置统一日志系统"""

    # 创建格式化器
    formatter = logging.Formatter(
        '[%(asctime)s] %(levelname)-7s | %(message)s',
        datefmt='%H:%M:%S'
    )

    # 控制台处理器
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(logging.INFO)

    # 文件处理器
    log_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'logs')
    os.makedirs(log_dir, exist_ok=True)
    file_handler = RotatingFileHandler(
        os.path.join(log_dir, 'app.log'),
        maxBytes=10 * 1024 * 1024,  # 10MB
        backupCount=5,
        encoding='utf-8'
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(logging.INFO)

    # 配置根日志器
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(console_handler)
    root_logger.addHandler(file_handler)

    # 静默第三方库
    logging.getLogger('werkzeug').setLevel(logging.WARNING)
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    logging.getLogger('ppocr').setLevel(logging.WARNING)
    logging.getLogger('faiss').setLevel(logging.WARNING)

    # 创建应用日志器
    logger = logging.getLogger('legal_rag')
    logger.setLevel(logging.INFO)

    # 请求日志（只记录 API 请求，忽略静态文件）
    @app.before_request
    def log_request_info():
        if request.path.startswith('/api/'):
            g.start_time = time.time()
            user = _get_user_tag()
            logger.info(f"--> [{user}] {request.method} {request.path}")

    @app.after_request
    def log_response_info(response):
        if request.path.startswith('/api/') and hasattr(g, 'start_time'):
            duration = time.time() - g.start_time
            user = _get_user_tag()
            logger.info(f"<-- [{user}] {request.method} {request.path} | {response.status_code} | {duration:.3f}s")
        return response

    return logger
