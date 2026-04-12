
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO
import os

db = SQLAlchemy()
redis_url = os.environ.get('CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0')
# 配置 message_queue 允许 Celery 跨进程发送 WebSocket 消息
socketio = SocketIO(cors_allowed_origins="*", message_queue=redis_url)