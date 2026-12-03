"""Cloudflare Python Worker for VFC Analyser (stage 1: website + health check).

Cloudflare serves the website itself from dist/ (see wrangler.toml [assets]); this Worker only answers /api/* and /ws.
The laptop server (app.py) keeps everything else for now, because it keeps state that a Worker cannot:
  - sign-in sessions and the headset hub live in memory  -> stage 2: a Durable Object (HeadsetHub) + D1
  - vfc.db is SQLite on disk                               -> stage 2: D1 (binding DB, schema.sql)
  - trial CSVs and reports are files in data/             -> stage 2: R2 (binding FILES)
Until then every other /api route answers 503, so a deployed copy can never take or lose participant data.
"""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="VFC Analyser (Cloudflare)", docs_url=None, redoc_url=None, openapi_url=None)

NOT_YET = (
    "This part of VFC Analyser still runs on the lab laptop only. "
    "Open the laptop's address (python3 serve.py prints it) to sign in and run tests."
)


@app.get("/api/health")
async def health():
    return {"ok": True, "where": "cloudflare", "stage": 1}


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def not_ported(rest: str):
    return JSONResponse({"detail": NOT_YET}, status_code=503)


@app.get("/ws")
async def no_socket(request: Request):
    return JSONResponse({"detail": NOT_YET}, status_code=503)


from workers import asgi  # noqa: E402  (Cloudflare's FastAPI adapter; only exists inside the Workers runtime)

Default = asgi.entrypoint(app)
