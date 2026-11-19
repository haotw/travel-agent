"""
API 依赖项
"""
from fastapi import Depends, HTTPException, status  # Depends 依赖注入；HTTPException 抛错；status 状态码常量
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials  # 从请求头取 Bearer 令牌
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句
from app.models.base import get_db  # 一个请求借一个数据库会话
from app.models.user import User  # 用户表
from app.utils.security import decode_access_token  # 解令牌的函数

security = HTTPBearer()  # 没带 Authorization 头就直接返回 401


# HTTPBearer：这是一种安全模型，它告诉 FastAPI：“我的接口要求前端必须在 HTTP 请求头里带上 Authorization: Bearer <token> 格式的数据”。
# 它就像安装了一个只能读特定格式门禁卡的读卡器。

async def get_current_user(  # 鉴权依赖：要登录的接口都写 Depends(get_current_user)
        credentials: HTTPAuthorizationCredentials = Depends(security),  # 第一关：有没有带令牌
        db: AsyncSession = Depends(get_db)  # 第三关要查库，借一个会话
) -> User:  # 通过后返回当前用户
    """
    获取当前登录用户（依赖注入）

    用法：
        @app.get("/me")
        async def get_me(user: User = Depends(get_current_user)):
            return user
    """

    token = credentials.credentials  # 提取出纯粹的 token 字符串

    # 解码 JWT
    payload = decode_access_token(token)

    if payload is None:  # 第二关：令牌解不开
        raise HTTPException(  # 抛 401，前端看到就跳登录
            status_code=status.HTTP_401_UNAUTHORIZED,  # 状态码 401
            detail="令牌无效或已过期"  # 提示语
        )  # 如果返回 None，说明 token 被篡改了或者过期了，直接抛出 401 Unauthorized (未授权) 异常，请求中断。

    user_id = payload.get("sub")  # 取令牌里存的用户 id

    if user_id is None:  # 令牌里没有 sub
        raise HTTPException(  # 按令牌格式错误处理
            status_code=status.HTTP_401_UNAUTHORIZED,  # 状态码 401
            detail="令牌格式错误"  # 提示语
        )  # 抛错写完了

    # 查询用户
    result = await db.execute(select(User).where(User.id == user_id))  # 每次都查一下数据库：账号删了，旧的令牌马上就不能用了
    user = result.scalar_one_or_none()  # 取一条，没有就是 None
    # SQLAlchemy 的特定方法。意思是：“从结果里取出唯一的那一行数据，转换成 User 对象；如果没查到，不要报错，返回 None

    if user is None:  # 第三关：人不在了，比如账号删了
        raise HTTPException(  # 旧令牌也不能再用
            status_code=status.HTTP_401_UNAUTHORIZED,  # 状态码 401
            detail="用户不存在"  # 提示语
        )  # 抛错写完了

    return user  # 三关都过，把用户交给接口

    # 这段代码最爽的地方在于“复用”。你只需要写一次这个复杂的验证逻辑，
    # 以后所有需要登录才能访问的接口，加一行代码就行了
