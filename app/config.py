
import os
from dotenv import load_dotenv
# 加载 back_env 文件中的环境变量
load_dotenv()


class Config:
    """基础配置"""
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-secret-key-for-legal-rag')
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY', 'dev-jwt-secret-key')
    # 向前兼容窗口期结束后设为 False，禁用旧密钥回退
    JWT_LEGACY_KEY_FALLBACK = False

    # PostgreSQL 数据库配置 — 必须通过环境变量 DATABASE_URL 设置
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL', '')
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Celery & Redis 配置 (Broker 和 Result Backend)
    broker_url = os.environ.get('CELERY_BROKER_URL', 'redis://:@127.0.0.1:6379/0')
    result_backend = os.environ.get('CELERY_RESULT_BACKEND', 'redis://:@127.0.0.1:6379/0')

    # OCR 引擎配置
    OCR_CONFIDENCE_THRESHOLD = 0.85  # 置信度阈值
    OCR_USE_ANGLE_CLS = True  # 是否启用方向分类
    OCR_LANG = 'ch'  # 识别语言
    OCR_ENABLE_MKLDNN = False  # Windows下默认关闭

class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False


# 配置映射字典
config_map = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'default': DevelopmentConfig
}