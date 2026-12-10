"""ScholarRadar's local FastAPI service and production frontend."""

from datetime import date as CalendarDate
import logging
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from scholarradar.automation import claim_job, configured_root, execute_job, pipeline_status
from scholarradar.catalog import compatible_day, find_papers, list_days, search_papers, sync_catalog
from scholarradar.embeddings import index_for_preferences
from scholarradar.pipeline import read_day
from scholarradar.preferences import DEFAULT_USER, read_feedback, recommend, set_feedback, train_preferences
from scholarradar.settings import read_settings, save_settings


LOGGER = logging.getLogger(__name__)
FRONTEND = Path(__file__).resolve().parents[1] / "frontend" / "dist"


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Feedback(StrictInput):
    paper_id: Annotated[str, Field(min_length=1, max_length=300)]
    vote: Annotated[int, Field(strict=True, ge=-1, le=1)]


class Weights(StrictInput):
    relevance: Annotated[float, Field(ge=0, le=1)]
    history: Annotated[float, Field(ge=0, le=1)]
    institution: Annotated[float, Field(ge=0, le=1)]


class Settings(StrictInput):
    frontier_budget: Annotated[int, Field(strict=True, ge=0, le=30)]
    historical_budget: Annotated[int, Field(strict=True, ge=0, le=20)]
    exploration_fraction: Annotated[float, Field(ge=0, le=0.5)]
    minimum_relevance: Annotated[float, Field(ge=0, le=1)]
    weights: Weights


class PipelineRequest(StrictInput):
    date: CalendarDate | None = None


def create_app(root=None, frontend=None):
    root = Path(root) if root is not None else configured_root()
    frontend = Path(frontend) if frontend is not None else FRONTEND
    database = root / "analysis.sqlite3"
    service = FastAPI(title="ScholarRadar", version="1.0.0")
    hosts = os.environ.get("SCHOLARRADAR_TRUSTED_HOSTS", "localhost,127.0.0.1,[::1],testserver").split(",")
    service.add_middleware(TrustedHostMiddleware, allowed_hosts=[host.strip() for host in hosts])

    @service.middleware("http")
    async def same_origin_writes(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method in {"PUT", "POST"} and origin:
            host = request.headers.get("host")
            if origin not in {f"http://{host}", f"https://{host}"}:
                return JSONResponse({"detail": "请求必须来自当前 ScholarRadar 网站"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def with_votes(papers):
        votes = read_feedback(database)
        return [{**paper, "vote": votes.get(paper["paper_id"], 0)} for paper in papers]

    @service.get("/api/health")
    def health():
        return {"status": "ok"}

    @service.get("/api/archive")
    def archive():
        return {"days": list_days(sync_catalog(root))}

    @service.get("/api/daily/{release}")
    def daily(release: str):
        if release == "latest":
            days = list_days(sync_catalog(root))
            if not days:
                raise HTTPException(404, "暂无归档，可在流水线页面运行采集")
            release = days[0]["publication_date"]
        try:
            day = compatible_day(read_day(root, release))
        except ValueError as error:
            raise HTTPException(422, "归档日期须使用 YYYY-MM-DD") from error
        except FileNotFoundError as error:
            raise HTTPException(404, "该日期暂无归档") from error
        day["papers"] = with_votes(day["papers"])
        day["historical_papers"] = with_votes(day["historical_papers"])
        return day

    @service.get("/api/papers")
    def papers(q: Annotated[str, Query(max_length=300)] = "",
               source: Literal["all", "frontier", "historical"] = "all",
               limit: Annotated[int, Query(ge=1, le=100)] = 20,
               offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0):
        found, total = search_papers(sync_catalog(root), query=q, source=source, limit=limit, offset=offset)
        return {"papers": with_votes(found), "total": total}

    @service.put("/api/feedback")
    def feedback(body: Feedback):
        paper_id = body.paper_id.strip()
        key = (paper_id, None)
        found = find_papers(sync_catalog(root), [key])
        if key not in found:
            raise HTTPException(404, "在归档中找不到这篇论文")
        result = set_feedback(database, DEFAULT_USER, paper_id, body.vote)
        try:
            if body.vote:
                index_for_preferences(database, [found[key]])
            training = train_preferences(database)
        except Exception as error:
            LOGGER.exception("Vote saved but preference training is pending")
            training = {"status": "pending", "error": type(error).__name__}
        return {**result, "training": training}

    @service.get("/api/recommendations")
    def recommendations(limit: Annotated[int, Query(ge=1, le=50)] = 20):
        catalog = sync_catalog(root)
        ranked = recommend(database, limit=limit, catalog=catalog)
        if ranked["papers"]:
            sources = find_papers(catalog, [(row["paper_id"], row["version"]) for row in ranked["papers"]])
            scored = [{**sources[key], "preference_probability": row["probability"], "preference_score": row["score"]}
                      for row in ranked["papers"] if (key := (row["paper_id"], row["version"])) in sources]
            if scored:
                return {"status": "personalized", "papers": with_votes(scored)}
        rated = [paper_id for paper_id, vote in read_feedback(database).items() if vote]
        candidates, _ = search_papers(catalog, limit=limit, exclude=rated)
        return {"status": "fallback", "papers": with_votes(candidates)}

    @service.get("/api/knowledge")
    def knowledge(q: Annotated[str, Query(max_length=300)] = ""):
        from scholarradar.knowledge import list_ideas

        return {"ideas": list_ideas(root, query=q)}

    @service.get("/api/knowledge/{idea_id}")
    def idea(idea_id: str):
        from scholarradar.knowledge import get_idea

        result = get_idea(root, idea_id)
        if result is None:
            raise HTTPException(404, "该研究思想不存在")
        return result

    @service.get("/api/inspirations")
    def inspirations():
        from scholarradar.knowledge import list_inspirations

        return {"inspirations": list_inspirations(root)}

    @service.get("/api/settings")
    def settings():
        return read_settings(root)

    @service.put("/api/settings")
    def update_settings(body: Settings):
        try:
            return save_settings(root, body.model_dump())
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @service.get("/api/pipeline")
    def status():
        return pipeline_status(root)

    @service.post("/api/pipeline", status_code=202)
    def start(background: BackgroundTasks, body: PipelineRequest | None = None):
        release = body.date.isoformat() if body and body.date else None
        lock, state = claim_job(root, release)
        if lock is None:
            raise HTTPException(409, "已有流水线正在运行")
        background.add_task(execute_job, root, lock, state)
        return state

    if (frontend / "assets").is_dir():
        service.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

    @service.get("/{path:path}", include_in_schema=False)
    def website(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "接口不存在")
        target = (frontend / path).resolve()
        if target.is_relative_to(frontend.resolve()) and target.is_file():
            return FileResponse(target)
        index = frontend / "index.html"
        if not index.is_file():
            raise HTTPException(503, "尚未构建前端，可在 frontend/ 运行 npm ci 和 npm run build")
        return FileResponse(index)

    return service


app = create_app()
