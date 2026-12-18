"""运行摘要与分页事件接口；同步 recorder 操作由 FastAPI 线程池执行。"""
from fastapi import APIRouter, HTTPException, Query


def run_router(recorder):
    router = APIRouter(prefix="/api")

    @router.get("/stats")
    def stats():
        return recorder.stats()

    @router.get("/runs")
    def runs(limit: int = Query(50, ge=1, le=100), compact: bool = False):
        if compact:
            return recorder.list_run_summaries(limit)
        return recorder.list_runs(limit=limit, include_events=False)

    @router.get("/runs/{rid}")
    def run_detail(rid: str, event_limit: int = Query(200, ge=1, le=500),
                   event_offset: int = Query(0, ge=0)):
        result = recorder.get_run(rid, event_limit=event_limit, event_offset=event_offset)
        if result is None:
            raise HTTPException(404, "运行记录不存在")
        return result

    return router
