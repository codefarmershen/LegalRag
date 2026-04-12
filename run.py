
from app import create_app
from app.extensions import db, socketio # 引入 socketio
from app.tasks.celery_app import celery_ext

app = create_app('development')
celery = celery_ext

with app.app_context():
    db.create_all()

if __name__ == '__main__':
    # 使用 socketio.run 启动
    socketio.run(app, host='0.0.0.0', port=5000)