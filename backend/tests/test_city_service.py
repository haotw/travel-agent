from app.services.city_service import list_cities


def test_city_list_reads_builtin_data_directly():
    cities = list_cities()
    assert len(cities) >= 300
    assert {"name": "北京", "province": "北京"} in cities


def test_city_search_matches_city_or_province():
    assert list_cities("合肥") == [{"name": "合肥", "province": "安徽"}]
    assert {city["province"] for city in list_cities("安徽")} == {"安徽"}
