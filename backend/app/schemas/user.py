"""
用户相关的 Pydantic 模型
"""
from pydantic import BaseModel, EmailStr, Field  # BaseModel 定结构；EmailStr 校验邮箱；Field 配规则
from typing import Optional, Dict, Any  # 类型提示
from datetime import datetime  # 时间字段的类型
import uuid  # id 字段的类型


class UserRegister(BaseModel):  # 注册的入参
    """用户注册"""
    username: str = Field(..., min_length=1, max_length=50)  # 用户名必填，1 到 50 个字
    email: EmailStr  # 邮箱格式不对直接 422
    password: str = Field(..., min_length=6)  # 密码至少 6 位


class UserLogin(BaseModel):  # 登录的入参
    """用户登录"""
    username: str  # 用户名
    password: str  # 密码


class UserResponse(BaseModel):  # 只返回列出来的字段：password_hash 没列，就永远不会返回出去
    """用户信息响应"""
    id: uuid.UUID  # 用户 id
    username: str  # 用户名
    email: str  # 邮箱
    preferences: Optional[Dict[str, Any]] = None  # 偏好设置，可以没有
    created_at: datetime  # 注册时间

    class Config:  # 这个模型的配置
        from_attributes = True  # 允许直接读 ORM 对象的属性


class TokenResponse(BaseModel):  # 登录、注册成功后返回这个
    """令牌响应"""
    access_token: str  # 登录令牌
    token_type: str = "bearer"  # 令牌类型，前端拼请求头要用
    user: UserResponse  # from_attributes = True：让这个 Pydantic 模型可以直接读 SQLAlchemy 的数据库对象
