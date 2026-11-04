"""HTTP routes for token views."""
from fastapi import APIRouter
from typing import Optional
from .ledger_view import _token_summary, _token_series, _token_turns


def ledger_router(_data_dir):
    router = APIRouter()
    @router.get("/api/tokens/summary")
    def tokens_summary():
        """成本 Tab：累计 token / 缓存命中率 / 每轮平均 / 按 session 拆分。"""
        return _token_summary(_data_dir)

    @router.get("/api/tokens/series")
    def tokens_series(bucket_ms: int = 60000):
        """成本 Tab：按时间桶聚合的 token 曲线。"""
        return _token_series(_data_dir, bucket_ms)

    @router.get("/api/tokens/turns")
    def tokens_turns(session_id: Optional[str] = None, limit: int = 200):
        """成本 Tab：逐请求明细（哪一轮最贵）。"""
        return _token_turns(_data_dir, session_id, limit)

    return router
