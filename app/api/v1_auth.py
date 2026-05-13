
import os
import logging
from flask import Blueprint, request, jsonify
from flask_jwt_extended import create_access_token
from app.extensions import db, limiter
from app.models.core import User
import datetime
from werkzeug.security import generate_password_hash, check_password_hash

logger = logging.getLogger(__name__)

bp = Blueprint('auth', __name__)


@bp.route('/login', methods=['POST'])
@limiter.limit("10 per minute")
def login():
    """账号密码登录"""
    data = request.json
    username = data.get('username')
    password = data.get('password')
    client_ip = request.remote_addr

    logger.info(f"登录请求: username={username}, IP={client_ip}")

    if not username or not password:
        logger.warning(f"登录失败: 账号或密码为空 | username={username}, IP={client_ip}")
        return jsonify({"code": 400, "message": "账号和密码不能为空"}), 400

    user = User.query.filter_by(username=username).first()

    # 自动初始化 admin 账号机制
    if username == 'admin' and not user:
        # 安全加固：如果设置了 ADMIN_BOOTSTRAP_PASSWORD 环境变量，则必须匹配才能创建 admin
        bootstrap_pwd = os.environ.get('ADMIN_BOOTSTRAP_PASSWORD')
        if bootstrap_pwd and password != bootstrap_pwd:
            logger.warning(f"Admin 初始化失败: 初始化密码错误 | IP={client_ip}")
            return jsonify({"code": 403, "message": "管理员初始化密码错误，请联系部署人员获取正确的初始化密码。"}), 403
        if not bootstrap_pwd:
            logger.warning("未设置 ADMIN_BOOTSTRAP_PASSWORD 环境变量，admin 账号使用首次登录密码创建。建议在生产环境中设置该变量。")
        user = User(username='admin', password_hash=generate_password_hash(password))
        db.session.add(user)
        db.session.commit()
        logger.info(f"Admin 账号自动创建成功 | IP={client_ip}")

    # 普通用户自动注册机制
    elif not user:
        user = User(username=username, password_hash=generate_password_hash(password))
        db.session.add(user)
        db.session.commit()
        logger.info(f"新用户自动注册成功: username={username}, user_id={user.id} | IP={client_ip}")

    # 已存在用户的严格密码校验
    else:
        # 安全拦截：旧版本遗留的 mock_sms_login 账号必须由管理员重置密码后才能登录
        if user.password_hash == "mock_sms_login":
            logger.warning(f"登录失败: 账号需要重置密码 | username={username}, IP={client_ip}")
            return jsonify({
                "code": 403,
                "message": "该账号需要重置密码，请联系系统管理员进行密码重置。"
            }), 403
        # 正常密码比对
        if not check_password_hash(user.password_hash, password):
            logger.warning(f"登录失败: 密码错误 | username={username}, IP={client_ip}")
            return jsonify({"code": 401, "message": "账号或密码错误"}), 401

    # 账号状态核查 (实时拦截被封禁用户)
    if not user.is_active:
        logger.warning(f"登录失败: 账号已被封禁 | username={username}, user_id={user.id}, IP={client_ip}")
        return jsonify({
            "code": 403,
            "message": "您的账号已被封禁，暂无法登录，请联系系统管理员。"
        }), 403

    # 签发 JWT 令牌
    access_token = create_access_token(
        identity=str(user.id),
        expires_delta=datetime.timedelta(days=7),
        additional_headers={"kver": 2}
    )

    logger.info(f"登录成功: username={username}, user_id={user.id} | IP={client_ip}")

    return jsonify({
        "code": 200,
        "message": "登录成功",
        "data": {
            "token": access_token,
            "user_id": str(user.id),
            "username": username  # 统一返回 username
        }
    })