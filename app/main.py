"""HTTP entry point for Cloud Run.

Deploy with authentication required: only Cloud Scheduler's service
account may call /tick (see docs/DEPLOY.md).
"""

from __future__ import annotations

import logging
from functools import lru_cache

from fastapi import FastAPI

from .config import load_settings
from .deps import Deps, build
from .tick import tick

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="email-secretary")


@lru_cache(maxsize=1)
def deps() -> Deps:
    return build(load_settings())


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.post("/tick")
def run_tick() -> dict:
    return tick(deps())
