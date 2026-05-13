
import os
from flask_socketio import SocketIO

_socketio = None


def get_emitter():
    """获取复用的 SocketIO 发射器实例（仅用于 emit，不监听）"""
    global _socketio
    if _socketio is None:
        redis_url = os.environ.get('CELERY_BROKER_URL', 'redis://@127.0.0.1:6379/0')
        _socketio = SocketIO(message_queue=redis_url)
    return _socketio
