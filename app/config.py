
import os
from dotenv import load_dotenv
# 加载 .env 文件中的环境变量
load_dotenv()


class Config:
    """基础配置"""
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-secret-key-for-legal-rag')

    # windwos:PostgreSQL 数据库配置
    # SQLALCHEMY_DATABASE_URI = os.environ.get(
    #     'DATABASE_URL',
    #     'postgresql://postgres:147Shen...@localhost:5432/legal_rag_db'
    # )

    # centos:PostgreSQL 数据库配置
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL',
        'postgresql://rag_user:147Shen...@127.0.0.1:5432/legal_rag_db'
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # windwos:Celery & Redis 配置 (Broker 和 Result Backend)
    # CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://:123456@localhost:6379/0')
    # CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'redis://:123456@localhost:6379/0')

    # centos: Celery & Redis 配置 (Broker 和 Result Backend)
    CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://:@127.0.0.1:6379/0')
    CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'redis://:@127.0.0.1:6379/0')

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