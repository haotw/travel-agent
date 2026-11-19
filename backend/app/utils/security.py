"""
安全工具（密码加密、JWT）
"""
from datetime import datetime, timedelta  # 算令牌的过期时间
from typing import Optional  # Optional：过期时长可以不传
import bcrypt  # bcrypt：专门给密码做哈希，自带盐
import jwt  # jwt：签发和解析登录令牌
from app.config import settings  # JWT 密钥从配置里拿


# ============== 密码加密 ==============

def hash_password(password: str) -> str:  # 密码转成哈希，数据库只存这个
    """哈希密码"""
    salt = bcrypt.gensalt()  # 每次随机加盐
    return bcrypt.hashpw(password.encode(), salt).decode()  # bcrypt 只收字节，所以先编码，算完再解码存字符串


def verify_password(plain_password: str, hashed_password: str) -> bool:  # 校验密码对不对
    """验证密码"""
    return bcrypt.checkpw(plain_password.encode(), hashed_password.encode())  # 从哈希里取出盐，再算一次比较；原文不用解密


# ============== JWT ==============

SECRET_KEY = settings.jwt_secret_key  # 用单独的 JWT 密钥（以前借用的是 dashscope_api_key）
ALGORITHM = "HS256"  # 签名算法，服务端用同一个密钥签和验
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 天


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:  # 签发令牌
    """创建 JWT 访问令牌"""
    to_encode = data.copy()  # 复制一份，不改调用方传的字典

    if expires_delta:  # 调用方指定了过期时长
        expire = datetime.utcnow() + expires_delta  # 按它算过期时间
    else:  # 没指定
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)  # 默认 7 天后过期

    to_encode.update({"exp": expire})  # 把过期时间放进令牌，PyJWT 解码时会自动检查

    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)  # 用密钥签名，令牌能看不能改
    return encoded_jwt  # 把令牌交回去


def decode_access_token(token: str) -> Optional[dict]:  # 解令牌，解不开一律返回 None
    """解码 JWT 令牌"""
    try:  # 下面几种错误都要接住
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])  # 验签名，也验过期时间
        return payload  # 通过了，返回令牌里的内容
    except jwt.ExpiredSignatureError:  # 过期了
        return None  # 按解不开算
    except jwt.InvalidTokenError:  # 被改过的、伪造的、乱码的令牌，都在这里变成 None
        return None  # 按解不开算