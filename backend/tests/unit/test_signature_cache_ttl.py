"""段签名缓存的 TTL：到点必须失效（高铁"没结果"也缓存 90 秒，靠它兜底）"""
from app.capabilities.base import payload_cache as pc


def test_cache_hits_before_ttl():
    cache = pc.SignatureCache("test", ttl_seconds=90)
    cache.store("conv", "sig", {"ok": 1})
    assert cache.get("conv", "sig") == {"ok": 1}


def test_cache_expires_after_ttl(monkeypatch):
    cache = pc.SignatureCache("test", ttl_seconds=90)
    cache.store("conv", "sig", {"ok": 1})
    now = pc.time.monotonic()
    monkeypatch.setattr(pc.time, "monotonic", lambda: now + 91)
    assert cache.get("conv", "sig") is None


def test_cache_without_ttl_never_expires():
    cache = pc.SignatureCache("test")
    cache.store("conv", "sig", {"ok": 1})
    assert cache.get("conv", "sig") == {"ok": 1}


def test_empty_payload_can_be_cached():
    # 高铁某段没班次也要缓存：调用方不传 is_complete，默认就存
    cache = pc.SignatureCache("test", ttl_seconds=90)
    cache.store("conv", "sig", {"segments": []})
    assert cache.get("conv", "sig") == {"segments": []}
