"""全国城市数据服务：直接读取代码内置的城市清单。"""

from app.data.cities import CITY_PROVINCE


# 进程启动导入模块时转换一次；接口请求不访问数据库或缓存服务。
_CITIES = [{"name": name, "province": province} for name, province in CITY_PROVINCE.items()]


def list_cities(q: str = "") -> list[dict]:
    """读取内置城市列表；q 非空时按城市名或省份子串匹配。"""
    q = q.strip()
    if not q:
        return _CITIES
    return [city for city in _CITIES if q in city["name"] or q in city["province"]]
