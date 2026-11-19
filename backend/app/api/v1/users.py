"""
用户管理 API
"""
from fastapi import APIRouter, Depends, HTTPException, status  # 路由、依赖注入、抛错、状态码常量
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句
from app.models.base import get_db  # 一个请求借一个数据库会话
from app.models.user import User  # 用户表
from app.schemas.user import UserRegister, UserLogin, UserResponse, TokenResponse  # 入参和出参的结构
from app.utils.security import hash_password, verify_password, create_access_token  # 密码哈希、校验密码、签令牌
from app.api.dependencies import get_current_user  # 鉴权依赖

router = APIRouter(prefix="/users", tags=["用户管理"])  # 这组接口都挂在 /users 下面


@router.post("/register", response_model=TokenResponse)  # 注册接口，返回令牌和用户信息
async def register(  # 注册
        user_data: UserRegister,  # 请求体，FastAPI 自动校验
        db: AsyncSession = Depends(get_db)  # 借一个数据库会话
):  # 参数写完了
    """用户注册"""

    # 检查用户名是否存在
    result = await db.execute(select(User).where(User.username == user_data.username))
    if result.scalar_one_or_none():  # 查到了说明用户名被占了
        raise HTTPException(  # 抛 400
            status_code=status.HTTP_400_BAD_REQUEST,  # 状态码 400
            detail="用户名已存在"  # 提示语
        )  # 抛错写完了

    # 检查邮箱是否存在
    result = await db.execute(select(User).where(User.email == user_data.email))
    if result.scalar_one_or_none():  # 查到了说明邮箱被占了
        raise HTTPException(  # 抛 400
            status_code=status.HTTP_400_BAD_REQUEST,  # 状态码 400
            detail="邮箱已被注册"  # 提示语
        )  # 抛错写完了

    # 创建用户
    user = User(
        username=user_data.username,  # 用户名
        email=user_data.email,  # 邮箱
        password_hash=hash_password(user_data.password),  # 明文密码当场加密，数据库里不存明文
        preferences={}  # 偏好先给空字典
    )  # 用户对象建好了

    db.add(user)  # 放进会话，还没写库
    await db.commit()  # 提交，真正写库
    await db.refresh(user)  # 重新读一遍，拿到数据库生成的字段

    # 生成 JWT
    access_token = create_access_token(data={"sub": str(user.id)})  # 注册完直接算登录

    return TokenResponse(  # 把令牌和用户信息一起返回
        access_token=access_token,  # 登录令牌
        user=UserResponse.from_orm(user)  # ORM 对象转成出参模型
    )  # 响应写完了

@router.post("/login", response_model=TokenResponse)  # 登录接口
async def login(  # 登录
        credentials: UserLogin,  # 请求体，FastAPI 自动校验
        db: AsyncSession = Depends(get_db)  # 借一个数据库会话
):  # 参数写完了
    """用户登录"""

    # 查询用户
    result = await db.execute(select(User).where(User.username == credentials.username))
    user = result.scalar_one_or_none()  # 取一条，没有就是 None

    if not user or not verify_password(credentials.password, user.password_hash):  # 不告诉对方是用户名错了还是密码错了
        raise HTTPException(  # 抛 401
            status_code=status.HTTP_401_UNAUTHORIZED,  # 状态码 401
            detail="用户名或密码错误"  # 提示语
        )  # 抛错写完了

    # 生成 JWT
    access_token = create_access_token(data={"sub": str(user.id)})

    return TokenResponse(  # 把令牌和用户信息一起返回
        access_token=access_token,  # 登录令牌
        user=UserResponse.from_orm(user)  # ORM 对象转成出参模型
    )  # 响应写完了


@router.get("/me", response_model=UserResponse)  # 查当前用户的接口
async def get_current_user_info(  # 获取当前用户
        user: User = Depends(get_current_user)  # 过了鉴权才能进来
):  # 参数写完了
    """获取当前用户信息"""
    return UserResponse.from_orm(user)  # 直接把鉴权拿到的用户返回