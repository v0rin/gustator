from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .domain import GustatorError, Submission
from .examples import SAMPLE
from .jobs import Jobs
from .router import timestamp
from .settings import HOST, Settings
from .sources import X, canonical_link
from .store import ACTIVE, KINDS, STATUSES, Store

ROOT = Path(__file__).parent
MAX_FORM_OVERHEAD = 1024 * 1024
MAX_WORD_LIMIT = 100_000
MAX_ROW_ID = 2**63 - 1
TEMPLATES = Jinja2Templates(directory=ROOT / "templates")
TEMPLATES.env.globals.update(
    statuses=STATUSES,
    kinds=KINDS,
    active=ACTIVE,
    stamp=timestamp,
    sample=SAMPLE,
    urlsplit=urlsplit,
)


def _text(fields, key: str) -> str | None:
    value = fields.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _redirect(key: int | None):
    return RedirectResponse(f"/brief/{key}" if key else "/", status_code=303)


def create_app(
    config: Settings, store: Store, token: str | None, transport: httpx.BaseTransport | None
):
    @asynccontextmanager
    async def lifespan(app):
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="gustator") as pool:
            app.state.jobs = Jobs(store, pool, transport)
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost", "[::1]"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if request.method == "POST":
            if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
                return PlainTextResponse("Local form submissions only.", status_code=403)
            size = request.headers.get("content-length")
            if (
                not size
                or not size.isdecimal()
                or int(size) > config.max_download_bytes + MAX_FORM_OVERHEAD
            ):
                return PlainTextResponse("Submission is too large.", status_code=413)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
            "object-src 'none'; form-action 'self'; style-src 'self' 'unsafe-inline'"
        )
        # no-referrer turns the Origin of normal HTML form posts into "null" in Chrome.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def render(request, template, **context):
        return TEMPLATES.TemplateResponse(
            request,
            template,
            {"settings": store.settings(config), "connected": bool(app.state.token), **context},
        )

    def lookup(key):
        if not 0 < key <= MAX_ROW_ID:
            raise HTTPException(404, "Brief not found")
        item = store.get(key)
        if not item:
            raise HTTPException(404, "Brief not found")
        return item

    @app.exception_handler(GustatorError)
    async def error(request: Request, exc: GustatorError):
        return render(request, "error.html", message=str(exc))

    @app.get("/")
    def library(request: Request):
        query = request.query_params
        q = _text(query, "q")
        kind = _text(query, "kind")
        status = _text(query, "status")
        rows = store.list(q, kind, status) if q else store.list("", kind, status)
        page = "cards.html" if request.headers.get("HX-Request") else "library.html"
        return render(
            request,
            page,
            rows=rows,
            q=q,
            kind=kind,
            status=status,
            busy=any(row["state"] in ACTIVE for row in rows),
        )

    @app.post("/create")
    async def submit(request: Request):
        async with request.form(max_files=1, max_part_size=config.max_download_bytes) as fields:
            link = _text(fields, "url")
            text = _text(fields, "text")
            post = _text(fields, "post")
            episode = _text(fields, "episode")
            link = canonical_link(link) if link else None
            file = fields.get("file")
            name, upload = None, None
            if isinstance(file, UploadFile) and file.filename:
                name = Path(file.filename).name
                upload = await file.read(config.max_download_bytes + 1)
                if not upload or len(upload) > config.max_download_bytes:
                    raise GustatorError("File empty or over the download limit.")
            if not (link or text or name) or (text and upload):
                raise GustatorError(
                    "Enter a link, paste text or attach one file. Use text or a file, not both."
                )
            if post and (not link or urlsplit(link).hostname not in X):
                raise GustatorError("Supply the X post URL for a post-versus-clip comparison.")
            submission = Submission(url=link, text=text, post=post, file_name=name, episode=episode)
            existing = None
            if "existing" in fields:
                try:
                    existing = int(fields["existing"])
                except (ValueError, TypeError) as exc:
                    raise GustatorError("Invalid library entry.") from exc
            elif link and (text or upload):
                existing = store.preview_for(link)
            if existing is not None:
                old = lookup(existing)
                if old["state"] in ACTIVE or link != old["url"] or old["model"] == SAMPLE:
                    raise GustatorError("Cannot replace this entry. Create a new brief.")
            key = app.state.jobs.enqueue(
                store.settings(config), app.state.token, submission, upload, existing
            )
            return _redirect(key)

    @app.get("/brief/{key}")
    def detail(request: Request, key: int):
        item = lookup(key)
        page = "result.html" if request.headers.get("HX-Request") else "detail.html"
        return render(request, page, item=item)

    @app.post("/brief/{key}/status")
    async def status(request: Request, key: int):
        status = _text(await request.form(), "status")
        if status not in STATUSES:
            raise GustatorError("Unknown reading status.")
        lookup(key)
        store.status(key, status)
        return _redirect(key)

    @app.post("/brief/{key}/delete")
    def delete(key: int):
        if lookup(key)["state"] in ACTIVE:
            raise GustatorError("Wait for the job to finish before removing this entry.")
        store.delete(key)
        return _redirect(None)

    @app.post("/examples/remove")
    def remove_examples():
        store.remove_examples(SAMPLE)
        return _redirect(None)

    @app.post("/settings")
    async def settings(request: Request):
        fields = await request.form()
        try:
            target, maximum = int(fields["target"]), int(fields["maximum"])
            if maximum > MAX_WORD_LIMIT:
                raise ValueError
            updated = config.with_length(target, maximum)
        except (KeyError, ValueError, TypeError) as exc:
            raise GustatorError("Use positive word limits, target ≤ maximum ≤ 100,000.") from exc
        secret = _text(fields, "key")
        if secret:
            if not secret.isascii() or not secret.isprintable() or " " in secret:
                raise GustatorError("Invalid OpenRouter key format.")
            app.state.token = secret
        if "disconnect" in fields:
            app.state.token = None
        store.set_length(updated)
        return _redirect(None)

    return app
