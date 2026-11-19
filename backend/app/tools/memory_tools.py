"""
长期记忆工具家族

5 把工具，把用户在对话中随口提到的偏好写入 Store：
- update_travel_style_tool          旅行风格
- update_dietary_restriction_tool   饮食禁忌
- update_food_preference_tool       饮食偏好
- update_accommodation_preference_tool  住宿偏好
- add_travel_record_tool            出行历史
"""
from langchain.tools import tool, ToolRuntime  # tool 把函数包成工具；ToolRuntime 让工具读得到状态

from app.core.state import TravelState  # 状态结构，给类型提示用
from app.core.store import get_user_memory_service  # 长期记忆服务
from app.utils.logger import app_logger  # 全项目共用的日志对象


# ============== 1️⃣ 旅行风格偏好 ==============

@tool  # 把下面的函数包成工具
async def update_travel_style_tool(  # 记旅行风格：只写长期记忆，不碰状态机
        styles: list[str],  # 模型传的风格
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> str:  # 返回一句话给模型
    """
    记录或更新用户的旅行风格偏好。

    当用户表达以下类型的偏好时调用此工具：
    - "我喜欢休闲度假" → ["休闲度假"]
    - "我喜欢体验文化" → ["文化探索"]
    - "我喜欢刺激的户外活动" → ["户外冒险"]
    - "我是个吃货，主要为了美食" → ["美食之旅"]
    - "我喜欢文化和美食" → ["文化探索", "美食之旅"]

    参数说明：
    - styles: 喜欢的旅行风格列表，举例(可以是其他旅行风格)：
      * 休闲度假（放松、度假、休息）
      * 文化探索（历史、博物馆、古迹）
      * 户外冒险（徒步、攀岩、极限运动）
      * 美食之旅（吃货、美食、小吃）
    """
    user_id = runtime.state.get("user_id")  # 取用户 id

    if not user_id:  # 没有用户身份
        return "⚠️ 未识别到用户身份，无法保存偏好"  # 存不了，告诉模型

    try:  # 存储可能失败，先兜着
        service = await get_user_memory_service()  # 拿长期记忆服务
        await service.update_travel_styles(user_id, styles)  # 合并去重后存起来

        app_logger.info(f"💾 保存旅行风格: {user_id} -> {styles}")  # 记一条
        return f"✅ 已记录您的旅行风格偏好：{', '.join(styles)}"  # 告诉模型存好了

    except Exception as e:  # 存失败了
        app_logger.error(f"❌ 保存旅行风格失败: {e}")  # 记一条
        return f"⚠️ 保存失败: {str(e)}"  # 只回话不抛异常，不影响主流程


# ============== 2️⃣ 饮食禁忌 ==============
@tool  # 把下面的函数包成工具
async def update_dietary_restriction_tool(  # 记饮食禁忌，推荐餐厅时要避开
        restrictions: list[str],  # 模型传的禁忌
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> str:  # 返回一句话给模型
    """
    记录或更新用户的饮食禁忌/过敏信息。

    当用户提到以下信息时调用：
    - "我是素食主义者"     → ["只吃素食"]
    - "我对海鲜过敏"       → ["海鲜过敏"]
    - "我不能吃麸质"       → ["无麸质"]
    - "我乳糖不耐受"       → ["乳糖不耐受"]
    - "我不爱吃牛肉"       → ["不爱吃牛肉"]

    参数说明：
    - restrictions: 饮食禁忌列表，参数举例(可以是其他饮食禁忌)：
      * 无麸质（麸质过敏）
      * 海鲜过敏
      * 花生过敏
      * 乳糖不耐受
      * 不吃牛肉
      * 不吃猪肉
      * 不吃羊肉
      * 鸡蛋过敏

    注意：这些信息对用户健康很重要，务必准确记录！

    """
    user_id = runtime.state.get("user_id")  # 取用户 id
    if not user_id:  # 没有用户身份
        return "⚠️ 未识别到用户身份，无法保存饮食禁忌"  # 存不了，告诉模型

    try:  # 存储可能失败，先兜着
        service = await get_user_memory_service()  # 拿长期记忆服务
        await service.update_dietary_restrictions(user_id, restrictions)  # 合并去重后存起来
        app_logger.info(f"💾 [memory] 保存饮食禁忌: {user_id} → {restrictions}")  # 记一条
        return (  # 告诉模型存好了
            f"✅ 已记录您的饮食禁忌：{', '.join(restrictions)}。"  # 说存了什么
            f"后续推荐会特别注意避开这些食物。"  # 后面会避开
        )  # 回话写完了
    except Exception as e:  # 存失败了
        app_logger.error(f"❌ 保存饮食禁忌失败: {e}")  # 记一条
        return f"⚠️ 保存失败: {str(e)}"  # 只回话不抛异常


# ============== 3️⃣ 饮食偏好 ==============
@tool  # 把下面的函数包成工具
async def update_food_preference_tool(  # 记饮食偏好
        preferences: list[str],  # 模型传的偏好
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> str:  # 返回一句话给模型
    """
    记录或更新用户的饮食口味偏好（喜欢吃什么）。

    当用户表达饮食喜好时调用：
    - "我喜欢吃辣"     → ["辣"]
    - "我喜欢甜食"     → ["甜"]
    - "我喜欢当地特色" → ["当地特色"]
    - "我偏好清淡口味" → ["清淡"]

    参数：
    - preferences: 口味/偏好列表（可多值）
      * 辣
      * 甜
      * 酸
      * 清淡
      * 重口味
      * 当地特色
      * 海鲜
      * 烧烤
      * 火锅
      * 面食
      * 米饭
      * 小吃
      * 西餐
      * 日料
      * 韩餐
    """
    user_id = runtime.state.get("user_id")  # 取用户 id
    if not user_id:  # 没有用户身份
        return "⚠️ 未识别到用户身份，无法保存饮食偏好"  # 存不了，告诉模型

    try:  # 存储可能失败，先兜着
        service = await get_user_memory_service()  # 拿长期记忆服务
        await service.update_food_preferences(user_id, preferences)  # 合并去重后存起来
        app_logger.info(f"💾 [memory] 保存饮食偏好: {user_id} → {preferences}")  # 记一条
        return f"✅ 已记录您的饮食偏好：{', '.join(preferences)}"  # 告诉模型存好了
    except Exception as e:  # 存失败了
        app_logger.error(f"❌ 保存饮食偏好失败: {e}")  # 记一条
        return f"⚠️ 保存失败: {str(e)}"  # 只回话不抛异常


# ============== 4️⃣ 住宿偏好 ==============

@tool  # 把下面的函数包成工具
async def update_accommodation_preference_tool(  # 记住宿偏好
        preferred_types: list[str] = None,  # 住宿类型，可以不传
        avg_budget_per_night: float = None,  # 每晚预算，可以不传
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> str:  # 返回一句话给模型
    """
    记录或更新用户的住宿偏好。

    当用户表达住宿喜好时调用此工具：
    - "我喜欢住有特色的民宿" → preferred_types=["有特色的民宿"]
    - "我习惯住五星级酒店" → preferred_types=["星级酒店"]
    - "住宿预算大概300一晚" → avg_budget_per_night=300
    - "我喜欢经济实惠的酒店，200左右就行" → preferred_types=["经济实惠的酒店"], avg_budget_per_night=200

    参数说明：
    - preferred_types: 偏好的住宿类型列表，参数举例(可以是其他偏好的住宿类型)：
      * 星级酒店（四星、五星级酒店）
      * 经济酒店（快捷酒店、连锁酒店）
      * 特色民宿（有特色的民宿、客栈）
      * 青年旅社（背包客、青旅）
    - avg_budget_per_night: 平均每晚预算（元），可选
    """
    user_id = runtime.state.get("user_id")  # 取用户 id
    if not user_id:  # 没有用户身份
        return "⚠️ 未识别到用户身份，无法保存住宿偏好"  # 存不了，告诉模型

    if not preferred_types and not avg_budget_per_night:  # 两样都没给
        return "⚠️ 请至少提供住宿类型或预算信息"  # 让模型至少给一样

    try:  # 存储可能失败，先兜着
        service = await get_user_memory_service()  # 拿长期记忆服务
        await service.update_accommodation_preference(  # 合并后存起来
            user_id=user_id,  # 属于哪个用户
            preferred_types=preferred_types,  # 住宿类型
            avg_budget=avg_budget_per_night,  # 每晚预算
        )  # 参数写完了

        parts = ["✅ 已记录您的住宿偏好："]  # 下面拼回话
        if preferred_types:  # 给了类型
            parts.append(f"类型 → {', '.join(preferred_types)}")  # 写上类型
        if avg_budget_per_night:  # 给了预算
            parts.append(f"预算 → 约 {avg_budget_per_night:.0f} 元/晚")  # 写上预算

        app_logger.info(f"💾 [memory] 保存住宿偏好: {user_id}")  # 记一条
        return "；".join(parts)  # 把回话拼好返回
    except Exception as e:  # 存失败了
        app_logger.error(f"❌ 保存住宿偏好失败: {e}")  # 记一条
        return f"⚠️ 保存失败: {str(e)}"  # 只回话不抛异常


# ============== 5️⃣ 出行历史 ==============

@tool  # 把下面的函数包成工具
async def add_travel_record_tool(  # 记一次去过的地方，后面推荐时避开
        destination: str,  # 目的地
        visited_attractions: list[str] = None,  # 去过的景点
        start_date: str = None,  # 开始日期，可以不传
        end_date: str = None,  # 结束日期，可以不传
        runtime: ToolRuntime[None, TravelState] = None  # 框架注入的运行时
) -> str:  # 返回一句话给模型
    """
    记录用户的历史出行记录。

    当用户提到过去的旅行经历时调用此工具：
    - "我去年去过西安" → destination="西安"
    - "我之前去过故宫和长城" → destination="北京", visited_attractions=["故宫", "长城"]
    - "上个月刚去了成都，玩了大熊猫基地" → destination="成都", visited_attractions=["大熊猫基地"]

    参数说明：
    - destination: 目的地名称（必填）
    - visited_attractions: 去过的景点列表（可选）
    - start_date: 出发日期 YYYY-MM-DD（可选）
    - end_date: 结束日期 YYYY-MM-DD（可选）

    记录出行历史的好处：
    - 避免重复推荐去过的地方
    - 了解用户的旅行经验水平
    - 提供更个性化的推荐
    """
    user_id = runtime.state.get("user_id")  # 取用户 id
    if not user_id:  # 没有用户身份
        return "⚠️ 未识别到用户身份，无法保存出行历史"  # 存不了，告诉模型

    if not destination:  # 没给目的地
        return "⚠️ 请提供目的地名称"  # 让模型给

    try:  # 存储可能失败，先兜着
        service = await get_user_memory_service()  # 拿长期记忆服务
        await service.add_completed_trip(  # 加一条旅行记录
            user_id=user_id,  # 属于哪个用户
            destination=destination,  # 目的地
            start_date=start_date or "",  # 没给日期就存空串
            end_date=end_date or "",  # 没给日期就存空串
            visited_attractions=visited_attractions or [],  # 没给景点就存空列表
        )  # 参数写完了

        msg = f"✅ 已记录您去过 {destination}"  # 下面拼回话
        if visited_attractions:  # 有景点
            msg += f"，游玩了：{', '.join(visited_attractions)}"  # 写上景点
        msg += "。后续推荐会尽量避免重复。"  # 告诉模型后面会避开

        app_logger.info(f"💾 [memory] 保存出行历史: {user_id} → {destination}")  # 记一条
        return msg  # 把回话返回
    except Exception as e:  # 存失败了
        app_logger.error(f"❌ 保存出行历史失败: {e}")  # 记一条
        return f"⚠️ 保存失败: {str(e)}"  # 只回话不抛异常