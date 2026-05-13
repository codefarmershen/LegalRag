
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import os

db = SQLAlchemy()
redis_url = os.environ.get('CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0')
socketio = SocketIO(
    cors_allowed_origins="*",
    message_queue=redis_url,
    async_mode='gevent'
)
limiter = Limiter(key_func=get_remote_address, default_limits=["200 per minute"])