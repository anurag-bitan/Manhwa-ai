from fastapi import Depends, FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from api.routers import upload
from api.routers import jobs
from api.routers import context
from core.auth import AuthenticatedUser, get_current_user
from core.config import settings
from db import database

app = FastAPI(title="Manhwa Video Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


app.include_router(upload.router)
app.include_router(jobs.router)
app.include_router(context.router)


@app.get("/")
async def root():
    return {"message": "Backend is running!"}

@app.get("/health")
async def health():
    return {"status": "ok"}

@app.get("/db-test")
async def db_test(
    _current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        await run_in_threadpool(database.ping)
        return {"db_connected": True}
    except Exception:
        return {"db_connected": False}
