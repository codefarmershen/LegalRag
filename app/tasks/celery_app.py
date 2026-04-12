
from celery import Celery

def make_celery(app_name=__name__):
    """
    创建一个基础的 Celery 实例。
    具体的 Flask 上下文绑定会在 Flask app 工厂函数中完成。
    """
    celery = Celery(app_name)
    # 自动发现 app/tasks 目录下的异步任务
    celery.autodiscover_tasks(['app.tasks'])
    return celery

# 导出一个全局的 celery 实例供 tasks 使用
celery_ext = make_celery('legal_rag_tasks')