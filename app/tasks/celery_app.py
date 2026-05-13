import os
import sys
import logging
from celery import Celery
from celery.signals import setup_logging

# 统一日志格式
formatter = logging.Formatter(
    '[%(asctime)s] %(levelname)-7s | %(message)s',
    datefmt='%H:%M:%S'
)

@setup_logging.connect
def config_loggers(*args, **kwargs):
    """配置 Celery 日志格式"""
    # 移除默认处理器
    root = logging.getLogger()
    root.handlers.clear()

    # 添加统一格式处理器
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    # 静默第三方库
    logging.getLogger('celery').setLevel(logging.WARNING)
    logging.getLogger('celery.worker').setLevel(logging.INFO)
    logging.getLogger('ppocr').setLevel(logging.WARNING)

def make_celery(app_name=__name__):
    """
    创建一个基础的 Celery 实例。
    """
    celery = Celery(
        app_name,
        include=['app.tasks.ingest_tasks', 'app.api.v1_chat']
    )
    is_windows = sys.platform.startswith('win')
    celery.conf.update(
        worker_pool='solo' if is_windows else 'prefork',
        worker_concurrency=1 if is_windows else min(os.cpu_count() or 4, 8),
        task_acks_late=True,
        prefetch_multiplier=1,
        task_time_limit=300,
        task_soft_time_limit=270,
    )
    return celery

celery_ext = make_celery('legal_rag_tasks')