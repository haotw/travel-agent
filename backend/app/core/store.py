"""
PostgreSQL Store 配置
长期记忆（用户级数据持久化）
"""
import asyncio  # asyncio：单例的锁，并发读两块记忆
from typing import Optional, List  # Optional、List 给类型提示用
from datetime import datetime, timezone  # 记更新时间，统一用 UTC
from contextlib import asynccontextmanager  # 把生成器函数变成 async with 能用的上下文
from langgraph.store.postgres import AsyncPostgresStore  # 把长期记忆存进 PostgreSQL 的 Store
from psycopg_pool import AsyncConnectionPool  # 异步连接池

from app.config import settings  # 连接串从配置里拿
from app.utils.logger import app_logger  # 全项目共用的日志对象
from app.core.memory_models import UserProfile, TravelHistory, TravelRecord, UserMemory  # 长期记忆的几个数据模型


# ============== StoreManager 单例 ==============

class StoreManager:  # 管 Store 的单例，写法和 CheckpointerManager 一样
    """Store 管理器（单例模式，与 Checkpointer 平行）"""

    _instance: Optional['StoreManager'] = None  # 类属性存唯一的实例
    _lock = asyncio.Lock()  # 类级别的锁，双重检查要用

    def __init__(self):  # 构造方法，这里不连库
        """Store 和连接池都等 initialize() 再建"""
        self.store: Optional[AsyncPostgresStore] = None  # Store，初始化后才有值
        self.pool: Optional[AsyncConnectionPool] = None  # 连接池，初始化后才有值

    @classmethod  # 类方法：不用先建对象就能调
    async def get_instance(cls) -> 'StoreManager':  # 取单例，第一次调用时才初始化
        """获取单例实例"""
        if cls._instance is None:  # 第一次检查：已经有了就不用抢锁
            async with cls._lock:  # 抢锁，防止并发时建出两份
                if cls._instance is None:  # 第二次检查：抢锁期间可能别人已经建好了
                    instance = cls()                 # 初始化成功后再对外可见（原因见 CheckpointerManager）
                    await instance.initialize()  # 先初始化好，连不上就在这抛异常
                    cls._instance = instance  # 全部成功才挂到单例上
        return cls._instance  # 把单例交回去

    async def initialize(self):  # 建连接池、建表
        """初始化 Store"""

        if self.store is not None:  # 已经初始化过
            app_logger.warning("Store 已初始化，跳过")  # 打个提醒
            return  # 不用再来一遍

        try:  # 连库可能失败
            app_logger.info("初始化 PostgreSQL Store...")  # 记一条

            self.pool = AsyncConnectionPool(  # 建连接池
                conninfo=settings.database_url,  # 连接串
                min_size=2,  # 最少留 2 个连接
                max_size=20,  # 最多 20 个连接
                timeout=30,  # 拿连接最多等 30 秒
                kwargs={"autocommit": True}  # LangGraph Store 建议开 autocommit
            )  # 连接池参数写完了

            await self.pool.open()  # 真正打开连接池

            self.store = AsyncPostgresStore(self.pool)  # 用这个连接池建 Store

            await self.store.setup()  # 自动建需要的表，已有就跳过
            app_logger.info("✅ Store 初始化完成")  # 到这才算好

        except Exception as e:  # 初始化失败走这里
            app_logger.error(f"❌ Store 初始化失败: {e}")  # 把原因记进日志
            raise  # 继续往外抛，启动时就能看到错

    async def close(self):  # 应用关闭时调
        """关闭底层连接池"""
        if self.store:  # Store 本身不用单独关
            # AsyncPostgresStore 本身通常不需要显式 close，
            # 但需要关掉它使用的连接池
            pass

        if self.pool:  # 连接池建过才关
            await self.pool.close()  # 关掉连接池
            app_logger.info("Store Connection Pool 已关闭")  # 记一条

    def get_store(self) -> AsyncPostgresStore:  # 拿 Store 对象
        """获取 Store 实例"""
        if self.store is None:  # 还没初始化就来拿，说明启动顺序错了
            raise RuntimeError("Store 未初始化，请先调用 initialize()")  # 直接报错
        return self.store  # 交回去


# ============== 便捷函数 ==============

async def get_store() -> AsyncPostgresStore:  # 给外面用的快捷函数
    """获取全局 Store 实例"""
    manager = await StoreManager.get_instance()  # 取单例
    return manager.get_store()  # 交回 Store


@asynccontextmanager  # 让它能写在 async with 里
async def store_lifespan():  # 给 main.py 的 lifespan 用：进来初始化，出去自动关
    """Store 生命周期管理器"""
    manager = await StoreManager.get_instance()  # 启动时把单例建好
    try:  # 后面不管发生什么都要关连接池
        yield manager.get_store()  # 把 Store 交出去，应用就在这段时间里跑
    finally:  # 应用要关了
        await manager.close()  # 关掉连接池


# ============== 用户长期记忆服务 ==============

class UserMemoryService:  # 长期记忆服务：业务代码只调它，不直接碰 Store
    """
    用户长期记忆服务
    提供用户画像和出行历史的 CRUD 操作
    """

    def __init__(self, store: AsyncPostgresStore):  # 构造方法，收 Store
        """store：get_store() 拿到的那一个"""
        self.store = store  # 存起来

    def _get_current_time(self) -> str:  # 取当前时间
        """获取当前时间字符串"""
        return datetime.now(timezone.utc).isoformat()  # 统一用 UTC，存成标准文本

    # ========== 用户画像操作 ==========

    async def get_user_profile(self, user_id: str) -> UserProfile:  # 读用户画像，读不到给一份空的
        """获取用户画像"""
        try:  # 存储可能失败，先兜着
            # namespace 是层次化的 tuple，第二段用 user_id 做隔离
            result = await self.store.aget(
                namespace=("user_profiles", user_id),  # 画像按用户分开存，用户 id 放进命名空间
                key="profile"  # 固定的键
            )  # 参数写完了

            if result and result.value:  # 读到了
                return UserProfile(**result.value)  # 转成模型对象返回

            # 从来没存过 → 返回空档案
            return UserProfile()

        except Exception as e:  # 读失败了
            app_logger.error(f"❌ 获取用户画像失败: {e}")  # 记一条
            return UserProfile()  # 给一份空的，长期记忆不能拖垮主流程

    async def save_user_profile(self, user_id: str, profile: UserProfile):  # 存用户画像
        """保存用户画像"""
        profile.updated_at = self._get_current_time()  # 记下更新时间

        await self.store.aput(  # 写进 Store
            namespace=("user_profiles", user_id),  # 画像的命名空间
            key="profile",  # 固定的键
            value=profile.model_dump()  # Pydantic → dict
        )  # 参数写完了

        app_logger.info(f"保存用户画像: {user_id}")  # 记一条

    async def update_travel_styles(self, user_id: str, styles: List[str]):  # 更新旅行风格：新旧合并去重
        """更新旅行风格偏好（合并去重）"""
        profile = await self.get_user_profile(user_id)  # 先读现有画像
        # 用 set 合并，避免重复
        current_styles = set(profile.travel_styles)
        current_styles.update(styles)  # 把新的并进去
        profile.travel_styles = list(current_styles)  # 转回列表存好

        await self.save_user_profile(user_id, profile)  # 存回去

    async def update_dietary_restrictions(self, user_id: str, restrictions: List[str]):  # 更新饮食禁忌
        """更新饮食禁忌（合并去重）"""
        profile = await self.get_user_profile(user_id)  # 先读现有画像
        current = set(profile.dietary_restrictions)  # 转成集合，方便去重
        current.update(restrictions)  # 把新的并进去
        profile.dietary_restrictions = list(current)  # 转回列表存好

        await self.save_user_profile(user_id, profile)  # 存回去

    async def update_food_preferences(self, user_id: str, preferences: List[str]):  # 更新饮食偏好
        """更新饮食偏好（合并去重）"""
        profile = await self.get_user_profile(user_id)  # 先读现有画像
        current = set(profile.food_preferences)  # 转成集合，方便去重
        current.update(preferences)  # 把新的并进去
        profile.food_preferences = list(current)  # 转回列表存好

        await self.save_user_profile(user_id, profile)  # 存回去

    # ========== 出行历史操作 ==========

    async def get_travel_history(self, user_id: str) -> TravelHistory:  # 读出行历史，读不到给一份空的
        """获取出行历史"""
        try:  # 存储可能失败，先兜着
            result = await self.store.aget(  # 读 Store
                namespace=("travel_history", user_id),  # 历史和画像分开存，命名空间不同
                key="history"  # 固定的键
            )  # 参数写完了

            if result and result.value:  # 读到了
                return TravelHistory(**result.value)  # 转成模型对象返回

            return TravelHistory()  # 没数据就给一份空的

        except Exception as e:  # 读失败了
            app_logger.error(f"❌ 获取出行历史失败: {e}")  # 记一条
            return TravelHistory()  # 给一份空的

    async def save_travel_history(self, user_id: str, history: TravelHistory):  # 存出行历史
        """保存出行历史"""
        history.updated_at = self._get_current_time()  # 记下更新时间

        await self.store.aput(  # 写进 Store
            namespace=("travel_history", user_id),  # 历史的命名空间
            key="history",  # 固定的键
            value=history.model_dump()  # 转成字典再存
        )  # 参数写完了

        app_logger.info(f"保存出行历史: {user_id}")  # 记一条

    async def add_completed_trip(  # 加一条旅行记录
            self,  # 方法本身
            user_id: str,  # 属于哪个用户
            destination: str,              # 目的地
            start_date: str,  # 开始日期
            end_date: str,  # 结束日期
            visited_attractions: List[str] # 游玩过的景点列表
    ):  # 参数写完了
        """添加已完成的旅行记录"""
        history = await self.get_travel_history(user_id)  # 先读现有历史

        trip = TravelRecord(  # 建一条记录
            destination=destination,  # 目的地
            start_date=start_date,  # 开始日期
            end_date=end_date,  # 结束日期
            visited_attractions=visited_attractions  # 去过的景点
        )  # 记录建好了
        history.completed_trips.append(trip)  # 加进历史

        # 汇总去过的景点（去重）
        current_attractions = set(history.visited_attractions)
        current_attractions.update(visited_attractions)  # 把新景点并进汇总，推荐时避开
        history.visited_attractions = list(current_attractions)  # 转回列表存好

        await self.save_travel_history(user_id, history)  # 存回去

        app_logger.info(f"添加旅行记录: {user_id} -> {destination}")  # 记一条

    async def update_accommodation_preference(  # 更新住宿偏好
            self,  # 方法本身
            user_id: str,  # 属于哪个用户
            preferred_types: List[str] = None,  # 偏好类型
            avg_budget: float = None            # 每晚预算
    ):  # 参数写完了
        """更新住宿偏好"""
        history = await self.get_travel_history(user_id)  # 先读现有历史

        if preferred_types:  # 给了类型
            current_types = set(history.accommodation_preference.preferred_types)  # 转成集合
            current_types.update(preferred_types)  # 把新的并进去
            history.accommodation_preference.preferred_types = list(current_types)  # 转回列表存好

        if avg_budget:  # 给了预算
            old_budget = history.accommodation_preference.avg_budget_per_night  # 取旧预算
            if old_budget:  # 有旧预算
                # 有旧值就取平均，做"渐进式收敛"
                history.accommodation_preference.avg_budget_per_night = (old_budget + avg_budget) / 2
            else:  # 第一次记
                history.accommodation_preference.avg_budget_per_night = avg_budget  # 直接存

        await self.save_travel_history(user_id, history)  # 存回去

        app_logger.info(f"更新住宿偏好: {user_id}")  # 记一条

    # ========== 完整记忆操作 ==========

    async def get_user_memory(self, user_id: str) -> UserMemory:  # 读这个用户的全部记忆
        """获取用户完整的长期记忆（画像 + 历史，两次查询并行）"""
        # 用 asyncio.gather 让两次数据库查询并行发起，快一倍
        profile, history = await asyncio.gather(
            self.get_user_profile(user_id),  # 读画像
            self.get_travel_history(user_id)  # 读历史
        )  # 两个一起读，省时间

        return UserMemory(  # 打包成一个对象返回
            user_id=user_id,  # 属于哪个用户
            profile=profile,  # 画像
            history=history  # 历史
        )  # 打包完了

    async def format_memory_for_prompt(self, user_id: str) -> str:  # 把记忆拼成一段文字，塞进提示词
        """把用户记忆格式化成 Prompt 可以直接拼进去的文本"""
        memory = await self.get_user_memory(user_id)  # 读全部记忆

        parts = ["**用户历史偏好**："]  # 文字的开头

        # 用户画像
        if memory.profile.travel_styles:
            parts.append(f"- 旅行风格：{', '.join(memory.profile.travel_styles)}")  # 写上旅行风格

        if memory.profile.dietary_restrictions:  # 有饮食禁忌
            parts.append(f"- 饮食禁忌：{', '.join(memory.profile.dietary_restrictions)}")  # 写上

        if memory.profile.food_preferences:  # 有饮食偏好
            parts.append(f"- 饮食偏好：{', '.join(memory.profile.food_preferences)}")  # 写上

        # 出行历史
        if memory.history.completed_trips:
            # dict.fromkeys 去重能保住出行先后顺序，[-5:] 才真是"最近 5 个"。以前用 set 去重，顺序是乱的，
            # 取到的是随机 5 个，而且字符串哈希每次进程启动都不一样，同一个用户的系统提示词前后会变
            destinations = list(dict.fromkeys(t.destination for t in memory.history.completed_trips))
            parts.append(f"- 去过的目的地：{', '.join(destinations[-5:])}")  # 只写最近 5 个目的地，提示词不能太长

        visited_attractions = memory.history.visited_attractions  # 取去过的景点
        if visited_attractions:  # 有
            # 只写最近 10 个
            parts.append(f"- 去过的景点：{', '.join(visited_attractions[-10:])}（最近10个）")

        # 住宿偏好
        acc_pref = memory.history.accommodation_preference
        if acc_pref.preferred_types:  # 有住宿类型
            parts.append(f"- 住宿偏好：{', '.join(acc_pref.preferred_types)}")  # 写上

        if acc_pref.avg_budget_per_night:  # 有住宿预算
            parts.append(f"- 住宿预算：约 {acc_pref.avg_budget_per_night:.0f} 元/晚")  # 写上

        if len(parts) == 1:  # 只有开头那行，说明什么都没写
            return ""  # 没有历史数据，返回空字符串

        return "\n".join(parts)  # 用换行连起来


# ============== 服务实例便捷获取 ==============

async def get_user_memory_service() -> UserMemoryService:  # 拿长期记忆服务
    """获取用户记忆服务实例"""
    store = await get_store()  # 拿 Store
    return UserMemoryService(store)  # 包成服务返回