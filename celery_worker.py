
import logging
from app import create_app
from app.tasks.celery_app import celery_ext

logger = logging.getLogger('celery_worker')

# 简化启动日志
print("\n" + "="*50)
print("  Celery Worker 启动中...")
print("="*50 + "\n")

app = create_app('development')

# 将 Celery 与 Flask app 绑定，确保 worker 启动时 ContextTask 就位
from app import init_celery
init_celery(app, celery_ext)

print("="*50)
print("  Celery Worker 就绪，等待任务...")
print("="*50 + "\n")

celery = celery_ext
