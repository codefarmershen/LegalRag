
from gevent import monkey

monkey.patch_all()

from app import create_app
from app.extensions import db, socketio
from app.tasks.celery_app import celery_ext

app = create_app('development')
celery = celery_ext

if __name__ == '__main__':
    with app.app_context():
        db.create_all()

    socketio.run(app, host='127.0.0.1', port=5000)