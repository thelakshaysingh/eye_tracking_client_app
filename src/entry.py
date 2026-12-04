"""Cloudflare Python Worker for VFC Analyser (stage 1: website, sign-in and health check).

Cloudflare serves the website itself from dist/ (see wrangler.toml [assets]); this Worker only answers /api/* and /ws.
Sign-in checks the Worker secrets VFC_ADMIN_USER and VFC_ADMIN_PASSWORD and keeps the session in a signed cookie
(SESSION_SECRET), so it works on every Cloudflare copy of the Worker without a database.
The laptop server (app.py) keeps everything else for now, because it keeps state that a Worker cannot:
  - the headset hub lives in memory                       -> stage 2: a Durable Object (HeadsetHub)
  - vfc.db is SQLite on disk                               -> stage 2: D1 (binding DB, schema.sql)
  - trial CSVs and reports are files in data/             -> stage 2: R2 (binding FILES)
Until then every other /api route answers 503, so a deployed copy can never take or lose participant data.
"""
import hashlib
import hmac
import time

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

app = FastAPI(title="VFC Analyser (Cloudflare)", docs_url=None, redoc_url=None, openapi_url=None)

SESSION_HOURS = 12
NOT_YET = (
    "Signed in. Participants and tests still run on the lab laptop only for now. "
    "Open the laptop's address (python3 serve.py prints it) to run tests."
)


def secret(request: Request, name: str) -> str:
    """A Worker secret or variable (dashboard: Settings -> Variables and Secrets; locally: .dev.vars)."""
    env = request.scope.get("env")
    try:
        value = getattr(env, name)
    except AttributeError:
        return ""
    return "" if value is None else str(value)


def sign(request: Request, payload: str) -> str:
    key = secret(request, "SESSION_SECRET") or secret(request, "VFC_ADMIN_PASSWORD")
    return hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest()


def signed_in_user(request: Request) -> str:
    token = request.cookies.get("session", "")
    try:
        user, expires, mac = token.rsplit(".", 2)
        ok = hmac.compare_digest(mac, sign(request, f"{user}.{expires}")) and int(expires) > time.time()
    except ValueError:
        ok = False
    if not ok:
        raise HTTPException(401, "Sign in first")
    return user


@app.get("/api/health")
async def health():
    return {"ok": True, "where": "cloudflare", "stage": 1}


@app.post("/api/login")
async def login(body: dict, request: Request, response: Response):
    want_user, want_pass = secret(request, "VFC_ADMIN_USER"), secret(request, "VFC_ADMIN_PASSWORD")
    if not want_user or not want_pass:
        raise HTTPException(503, "Sign-in is not set up: add VFC_ADMIN_USER and VFC_ADMIN_PASSWORD as Worker secrets.")
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", ""))
    same_user = hmac.compare_digest(username.encode(), want_user.encode())
    same_pass = hmac.compare_digest(password.encode(), want_pass.encode())
    if not (same_user and same_pass):
        raise HTTPException(401, "Wrong username or password")
    expires = str(int(time.time()) + SESSION_HOURS * 3600)
    token = f"{username}.{expires}.{sign(request, f'{username}.{expires}')}"
    response.set_cookie("session", token, httponly=True, secure=True, samesite="lax", max_age=SESSION_HOURS * 3600)
    return {"user": username}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie("session")
    return {"ok": True}


@app.get("/api/me")
async def me(request: Request):
    return {"user": signed_in_user(request)}


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def not_ported(rest: str, request: Request):
    signed_in_user(request)
    return JSONResponse({"detail": NOT_YET}, status_code=503)


@app.get("/ws")
async def no_socket(request: Request):
    return JSONResponse({"detail": NOT_YET}, status_code=503)


from workers import asgi  # noqa: E402  (Cloudflare's FastAPI adapter; only exists inside the Workers runtime)

Default = asgi.entrypoint(app)
