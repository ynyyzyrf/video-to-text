from __future__ import annotations
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from .config import ROOT, Settings
from .pipeline import Runner
from .task_queue import TaskQueue
from .summary_model import normalize_summary, mindmap_tree, xmind_bytes
from .auth import PlatformIdentity
from .worker_service import WorkerService
from .upload_guard import UploadGuard

def create_app(settings_factory=Settings.load, auth_transport=None) -> FastAPI:
    queue = TaskQueue()
    identity = PlatformIdentity(auth_transport)
    def runner():
        return Runner(settings_factory())

    @asynccontextmanager
    async def lifespan(app):
        r = runner()
        service=WorkerService(r,queue);app.state.worker_service=service
        try:
            await service.start()
            yield
        finally:
            await service.stop()

    app = FastAPI(title="視頻速讀驗證", lifespan=lifespan)
    def openapi():
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
        schema.setdefault('components', {})['securitySchemes'] = {
            'ApiKeyAuth': {'type':'apiKey','in':'header','name':'X-API-Key'},
            'PlatformToken': {'type':'http','scheme':'bearer'},
            'OmeToken': {'type':'http','scheme':'bearer','description':'OME access token injected server-side by the DaoStore gateway'},
        }
        for path, operations in schema['paths'].items():
            if path.startswith('/api/'):
                for method, operation in operations.items():
                    operation['security'] = [{'ApiKeyAuth':[],'OmeToken':[]},{'PlatformToken':[]}]
                    if method in {'post','put','patch','delete'}:
                        operation.setdefault('parameters', []).append({'name':'X-Video-Reader','in':'header','required':True,'schema':{'type':'string','enum':['1'],'default':'1'}})
        app.openapi_schema = schema
        return schema
    app.openapi = openapi
    if settings_factory().environment == 'local' and (ROOT / 'static').is_dir():
        app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")

    @app.middleware("http")
    async def local_guard(request: Request, call_next):
        cfg = settings_factory()
        if request.url.path.startswith('/api/'):
            if not app.state.worker_service.ready:
                return JSONResponse({'detail':'視頻服務正在恢復，請稍後重試'},status_code=503)
            try:
                user = await identity.profile(request.headers.get('authorization', ''), cfg, request.headers.get('x-api-key', ''))
                request.state.user_id = user.owner_id
                request.state.user_name = user.display_name
            except HTTPException as exc:
                return JSONResponse({'detail': exc.detail}, status_code=exc.status_code)
        if request.method in {"POST", "DELETE", "PUT", "PATCH"}:
            if request.headers.get("x-video-reader") != "1":
                return JSONResponse({"detail": "缺少同源請求標記"}, status_code=403)
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/") and origin not in cfg.cors_origins:
                return JSONResponse({"detail": "不允許跨站請求"}, status_code=403)
        if request.url.path == "/api/videos" and request.method == "POST":
            length = request.headers.get("content-length")
            try:
                if length and int(length) > settings_factory().video_max_bytes + 1024 * 1024:
                    return JSONResponse({"detail": "視頻超過服務端大小上限"}, status_code=413)
            except ValueError:
                return JSONResponse({"detail": "Content-Length 無效"}, status_code=400)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; "
            "connect-src 'self'; media-src 'self' blob:; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
        return response

    @app.get("/")
    async def index():
        if settings_factory().environment != 'local' or not (ROOT / 'static' / 'index.html').is_file():
            raise HTTPException(404, '前端由DaoStore託管')
        return FileResponse(ROOT / "static" / "index.html")

    @app.get('/healthz')
    async def health():
        r = runner()
        service=app.state.worker_service
        if not service.ready or service.task.done():
            return JSONResponse({'status':'recovering'},status_code=503)
        if r.cfg.database_url:
            try:
                with r.store.connect() as connection:
                    connection.execute('SELECT 1')
            except Exception:
                return JSONResponse({'status':'unavailable'},status_code=503)
        return {'status':'ok','storage':'postgresql' if r.cfg.database_url else 'local-files'}

    @app.get('/api/identity')
    async def current_identity(request: Request):
        return {'owner_id':request.state.user_id,'display_name':request.state.user_name}

    @app.get("/api/config")
    async def config():
        cfg = settings_factory()
        return {"key_configured": bool(cfg.api_key), "asr_model": cfg.asr_model,
                "llm_model": cfg.llm_model, "asr_max_audio_bytes": cfg.asr_max_audio_bytes,
                "video_max_bytes": cfg.video_max_bytes, "max_duration_seconds": 7200,
                "queue_max_pending": cfg.queue_max_pending,
                "processing_concurrency": 1, "mode": "local_fifo_queue"}

    @app.get("/api/queue")
    async def queue_status(request: Request):
        states = runner().store.list(request.state.user_id)
        ids = {s['id'] for s in states}
        return {"running_id": queue.running_id if queue.running_id in ids else None,
                "waiting_count": sum(s['stage']=='queued' for s in states),
                "uploading_count": sum(s['stage']=='uploading' for s in states), "processing_concurrency": 1}

    def get_state(r: Runner, job_id: str, request: Request):
        try:
            state = r.get(job_id)
            if state.get('owner_id', 'local') != request.state.user_id:
                raise HTTPException(404, "找不到任務")
            return queue.decorate(state)
        except (ValueError, FileNotFoundError):
            raise HTTPException(404, "找不到任務") from None

    @app.post("/api/videos", status_code=202)
    async def upload(request: Request, file: UploadFile = File(...)):
        r = runner()
        try:
            r.cfg.require_key()
        except ValueError as exc:
            raise HTTPException(503, str(exc)) from None
        name = file.filename or ""
        if not name or "/" in name or "\\" in name or len(name) > 240:
            raise HTTPException(400, "文件名稱無效")
        suffix = Path(name).suffix.lower()
        if suffix not in {".mp4", ".mov"}:
            raise HTTPException(415, "只支持 MP4、MOV")
        state = r.create(name, request.state.user_id, request.state.user_name)
        job_id = state["id"]
        try:
            queue.reserve(job_id, r.cfg.queue_max_pending)
        except ValueError as exc:
            r.update(job_id, stage="failed", error={"code": "queue_full", "message": str(exc)})
            r.cleanup(job_id)
            raise HTTPException(429, str(exc)) from None
        dest = r.directory(job_id) / "media" / ("video" + suffix)
        total = 0
        try:
            with dest.open("wb") as out:
                while chunk := await file.read(1024 * 1024):
                    total += len(chunk)
                    if total > r.cfg.video_max_bytes:
                        raise HTTPException(413, "視頻超過服務端大小上限")
                    await asyncio.to_thread(out.write, chunk)
            if not total:
                raise HTTPException(400, "文件為空")
            r.update(job_id, video_bytes=total)
            queue.enqueue(r, job_id)
        except BaseException:
            queue.uploading.discard(job_id)
            r.update(job_id, stage="failed", error={"code": "upload_failed", "message": "上傳未完成，請重新上傳"})
            r.cleanup(job_id)
            raise
        finally:
            await file.close()
        return queue.decorate(r.get(job_id))

    @app.get("/api/videos")
    async def listing(request: Request):
        r = runner()
        states = [queue.decorate(s) for s in r.store.list(request.state.user_id)]
        return sorted(states, key=lambda x: x["created_at"], reverse=True)

    @app.get("/api/videos/{job_id}")
    async def status(job_id: str, request: Request):
        return get_state(runner(), job_id, request)

    @app.get("/api/videos/{job_id}/result")
    async def result(job_id: str, request: Request):
        r = runner()
        state = get_state(r, job_id, request)
        data = {"state": state, "transcript": None, "summary": None, "summary_data": None, "mindmap": None, "segments": []}
        for key, filename in [("transcript", "transcript.txt"), ("summary", "summary.md")]:
            if state[key + "_available"]:
                try:
                    data[key] = r.store.read_artifact(job_id, filename)
                except (OSError, UnicodeError):
                    pass
        if state["transcript_available"]:
            try:
                raw = json.loads(r.store.read_artifact(job_id, 'transcript.json'))
                if isinstance(raw, dict) and isinstance(raw.get("segments"), list):
                    data["segments"] = raw["segments"]
            except (OSError, ValueError, UnicodeError):
                pass
        if state["summary_available"]:
            try:
                summary = normalize_summary(json.loads(r.store.read_artifact(job_id, 'summary.json')))
                data["summary_data"] = summary
                data["mindmap"] = mindmap_tree(summary)
            except (OSError, ValueError, UnicodeError):
                pass
        return data

    @app.post("/api/videos/{job_id}/retry-summary", status_code=202)
    async def retry(job_id: str, request: Request):
        r = runner()
        state = get_state(r, job_id, request)
        if state["stage"] != "failed" or not state["transcript_available"]:
            raise HTTPException(409, "僅支持對已保存逐字稿的失敗任務重試總結")
        try:
            r.cfg.require_key()
        except ValueError as exc:
            raise HTTPException(503, str(exc)) from None
        try:
            queue.reserve(job_id, r.cfg.queue_max_pending)
            queue.enqueue(r, job_id)
        except ValueError as exc:
            queue.uploading.discard(job_id)
            raise HTTPException(409, str(exc)) from None
        return queue.decorate(r.get(job_id))

    @app.post("/api/videos/{job_id}/cancel")
    async def cancel(job_id: str, request: Request):
        get_state(runner(), job_id, request)
        try:
            return queue.cancel(job_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/videos/{job_id}/download/{kind}")
    async def download(job_id: str, kind: str, request: Request):
        r = runner()
        state = get_state(r, job_id, request)
        if kind == "xmind":
            if not state["summary_available"]:
                raise HTTPException(404, "思維導圖尚未生成")
            try:
                tree = mindmap_tree(json.loads(r.store.read_artifact(job_id, 'summary.json')))
            except (OSError, ValueError, UnicodeError):
                raise HTTPException(404, "思維導圖結果無效") from None
            return Response(xmind_bytes(tree), media_type="application/vnd.xmind.workbook",
                            headers={"Content-Disposition": 'attachment; filename="summary.xmind"'})
        names = {"transcript": ("transcript.txt", "transcript_available"),
                 "summary": ("summary.md", "summary_available"),
                 "evidence": ("state.json", None)}
        if kind not in names:
            raise HTTPException(404, "找不到文件")
        filename, flag = names[kind]
        if flag and not state[flag]:
            raise HTTPException(404, "結果尚未生成")
        try:
            content = json.dumps(state, ensure_ascii=False, indent=2) if kind == 'evidence' else r.store.read_artifact(job_id, filename)
        except (OSError, ValueError, UnicodeError):
            raise HTTPException(404, '結果尚未生成') from None
        return Response(content, media_type='application/json' if kind=='evidence' else 'text/plain',
                        headers={'Content-Disposition': f'attachment; filename="{filename}"'})

    app.add_middleware(UploadGuard,settings_factory=settings_factory,queue=queue)
    app.add_middleware(CORSMiddleware, allow_origins=list(settings_factory().cors_origins),
                       allow_methods=['GET','POST','OPTIONS'], allow_headers=['Authorization','Content-Type','X-Video-Reader','X-API-Key'],
                       expose_headers=['Content-Disposition'], allow_credentials=False)
    return app

app = create_app()

