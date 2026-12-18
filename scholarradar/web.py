"""ScholarRadar's local FastAPI service and production frontend."""

from contextlib import asynccontextmanager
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
from starlette.concurrency import run_in_threadpool

from scholarradar.automation import claim_job, configured_root, execute_job, pipeline_status
from scholarradar.catalog import compatible_day, list_days, search_papers, sync_catalog
from scholarradar.embeddings import index_for_preferences
from scholarradar.fulltext import MAX_PDF_BYTES
from scholarradar.pipeline import read_day
from scholarradar.preferences import read_feedback, set_feedback, set_feedback_batch, train_preferences
from scholarradar.prefilter import PROFILE, PROFILE_USER
from scholarradar.settings import read_settings, save_settings
from scholarradar import knowledge_graph as graph, reading, scheduler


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


class PaperRef(StrictInput):
    paper_id: Annotated[str, Field(min_length=1, max_length=300)]
    version: Annotated[str, Field(min_length=1, max_length=40)]


class BatchFeedback(StrictInput):
    papers: Annotated[list[PaperRef], Field(min_length=1)]
    vote: Annotated[int, Field(strict=True, ge=-1, le=1)]


RelationType = Literal["is_a", "composed_of", "depends_on", "derived_from", "complements", "applied_in"]


class KnowledgeProblem(StrictInput):
    question: Annotated[str, Field(min_length=2, max_length=800, pattern=r".*\S.*")]


class PipelineRequest(StrictInput):
    date: CalendarDate | None = None
    stage: Literal["auto", "collect", "recommend", "rough", "deep", "report", "synthesize", "knowledge_weekly", "knowledge_monthly"] = "auto"
    papers: list[PaperRef] = Field(default_factory=list)
    include_ideas: bool | None = None
    resume: bool = False


class Schedule(StrictInput):
    enabled: bool
    time: str
    mode: Literal["auto", "manual"]


class ReadingChoices(StrictInput):
    papers: Annotated[list[PaperRef], Field(min_length=1)]
    action: Literal["skip", "restore", "save", "unsave", "queue", "dequeue"]


class Reference(StrictInput):
    reference: Annotated[str, Field(min_length=1, max_length=500)]
    depth: Literal["rough", "deep"]
    include_ideas: bool = False


def create_app(root=None, frontend=None):
    root = Path(root) if root is not None else configured_root()
    frontend = Path(frontend) if frontend is not None else FRONTEND
    database = root / "analysis.sqlite3"

    @asynccontextmanager
    async def lifespan(_):
        async with scheduler.polling(root):
            yield

    service = FastAPI(title="ScholarRadar", version="1.1.0", lifespan=lifespan)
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
        votes = read_feedback(database, PROFILE_USER)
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
        try:
            paper, = reading.resolve_papers(root, [(paper_id, None)])
        except ValueError as error:
            raise HTTPException(404, "在归档中找不到这篇论文") from error
        result = set_feedback(database, PROFILE_USER, paper_id, body.vote)
        try:
            if body.vote and paper.get("abstract"):
                index_for_preferences(database, [paper])
            training = train_preferences(database, PROFILE_USER)
        except Exception as error:
            LOGGER.exception("Vote saved but preference training is pending")
            training = {"status": "pending", "error": type(error).__name__}
        return {**result, "training": training}

    @service.put("/api/feedback/batch")
    def batch_feedback(body: BatchFeedback):
        try:
            papers = reading.resolve_papers(root, [(item.paper_id, item.version) for item in body.papers])
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        changed = set(set_feedback_batch(database, PROFILE_USER, [row["paper_id"] for row in papers], body.vote))
        training = {"status": "unchanged"}
        if changed:
            try:
                rows = [row for row in papers if row["paper_id"] in changed and row.get("abstract")]
                if body.vote and rows:
                    index_for_preferences(database, rows)
                training = train_preferences(database, PROFILE_USER)
            except Exception as error:
                LOGGER.exception("Batch votes saved but preference training is pending")
                training = {"status": "pending", "error": type(error).__name__}
        return {"changed": len(changed), "vote": body.vote, "training": training}

    @service.get("/api/digest")
    def digest(date: CalendarDate | None = None, view: Literal["all", "picks", "explore", "history", "classic"] = "all",
               minimum: Annotated[float, Query(ge=0, le=100)] = 0, maximum: Annotated[float, Query(ge=0, le=100)] = 100,
               topic: str = "", institution: str = "", author: str = "", keyword: str = "", state: str = "",
               offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 50):
        try:
            result = reading.digest(root, date.isoformat() if date else None, view, minimum, maximum,
                                    topic, institution, author, keyword, state, offset, limit)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        result["papers"] = with_votes(result["papers"])
        return result

    @service.get("/api/recommendations")
    def recommendations(limit: Annotated[int | None, Query(ge=1, le=50)] = None):
        current = reading.ranked_papers(root)
        status = "personalized" if any("preference_probability" in paper for paper in current) else "fallback"
        return {"status": status, "profile": PROFILE,
                "publication_date": current[0]["publication_date"] if current else None,
                "papers": with_votes(reading.choices(root, current[:limit]))}

    @service.get("/api/knowledge")
    def knowledge(q: Annotated[str, Query(max_length=300)] = "",
                  domain: Annotated[str, Query(max_length=80)] = "",
                  level: Annotated[int | None, Query(ge=0, le=2)] = None,
                  offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=200)] = 100):
        return graph.catalog(root, q, domain, level, offset, limit)

    @service.get("/api/knowledge/tree")
    def idea_tree(domain: Annotated[str, Query(max_length=80)] = ""):
        return graph.tree(root, domain)

    @service.get("/api/knowledge/applications/{application_id}")
    def idea_application(application_id: str):
        result = graph.application(root, application_id)
        if result is None:
            raise HTTPException(404, "该论文应用不存在")
        return result

    @service.post("/api/knowledge/problem")
    def knowledge_problem(body: KnowledgeProblem):
        from scholarradar.knowledge import investigate

        try:
            return investigate(root, body.question.strip())
        except ValueError as error:
            raise HTTPException(409, str(error)) from error

    @service.get("/api/knowledge/{idea_id}/graph")
    def idea_graph(idea_id: str, relation: Annotated[list[RelationType] | None, Query()] = None):
        result = graph.neighborhood(root, idea_id, relation or ())
        if result is None:
            raise HTTPException(404, "该研究思想不存在")
        return result

    @service.get("/api/knowledge/{idea_id}")
    def idea(idea_id: str, offset: Annotated[int, Query(ge=0)] = 0):
        result = graph.detail(root, idea_id, offset)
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

    @service.get("/api/schedule")
    def schedule():
        return {**scheduler.read_schedule(root), "last": scheduler.schedule_status(root),
                "last_recommendation": max(reading.digest_dates(root), default=None)}

    @service.put("/api/schedule")
    def set_schedule(body: Schedule):
        try:
            return scheduler.update_schedule(root, body.model_dump())
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @service.get("/api/reading")
    def reading_list():
        return {"papers": with_votes(reading.selected_readings(root))}

    @service.post("/api/reading/choices")
    def set_choices(body: ReadingChoices):
        try:
            return reading.update_choices(root, [(item.paper_id, item.version) for item in body.papers], body.action)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @service.post("/api/reading/reference", status_code=201)
    def add_reference(body: Reference):
        try:
            return reading.add_reference(root, body.reference, body.depth, body.include_ideas)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except OSError as error:
            raise HTTPException(502, "公开论文元数据暂时无法读取") from error

    @service.post("/api/reading/pdf", status_code=201)
    async def add_pdf(request: Request, title: Annotated[str, Query(max_length=300)],
                      depth: Literal["rough", "deep"] = "deep", include_ideas: bool = False):
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_PDF_BYTES:
                raise HTTPException(413, "PDF 最大为 32 MiB")
            content.extend(chunk)
        try:
            return await run_in_threadpool(reading.add_pdf, root, bytes(content), title, depth, include_ideas)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except FileNotFoundError as error:
            raise HTTPException(503, "请安装 Poppler pdftotext") from error

    @service.get("/api/pipeline")
    def status():
        return pipeline_status(root)

    @service.post("/api/pipeline", status_code=202)
    def start(background: BackgroundTasks, body: PipelineRequest | None = None):
        body = body or PipelineRequest()
        release = body.date.isoformat() if body.date else None
        manual = scheduler.read_schedule(root)["mode"] == "manual"
        if not body.resume and manual and (body.stage == "auto" or (body.stage in {"rough", "deep"} and not body.papers)):
            raise HTTPException(422, "请在推荐页选择论文并启动选读")
        if body.papers and body.stage not in {"rough", "deep", "synthesize"}:
            raise HTTPException(422, "仅粗读、精读和归纳接受论文选择")
        try:
            request = {**body.model_dump(exclude={"date", "resume"}), "manual": manual}
            lock, state = claim_job(root, release, request=request, resume=body.resume, manual=manual)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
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
