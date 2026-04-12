
from flask import Blueprint, request, jsonify
from flask_jwt_extended import create_access_token
from app.extensions import db
from app.models.core import User
import datetime

bp = Blueprint('auth', __name__)

@bp.route('/login', methods=['POST'])
def login():
    """模拟手机验证码登录"""
    data = request.json
    phone = data.get('phone')
    code = data.get('code')

    if not phone or not code:
        return jsonify({"code": 400, "message": "手机号和验证码不能为空"}), 400

    # 模拟验证约定万能验证码为 123456
    if code != "123456":
        return jsonify({"code": 401, "message": "验证码错误"}), 401

    # 查找用户，如果没有则自动注册
    user = User.query.filter_by(username=phone).first()
    if not user:
        user = User(username=phone, password_hash="mock_sms_login")
        db.session.add(user)
        db.session.commit()

    # 生成 JWT 令牌，有效期7天
    access_token = create_access_token(
        identity=str(user.id),
        expires_delta=datetime.timedelta(days=7)
    )

    return jsonify({
        "code": 200,
        "message": "登录成功",
        "data": {
            "token": access_token,
            "user_id": str(user.id),
            "phone": phone
        }
    })