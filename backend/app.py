from pathlib import Path
import json
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from backend.github import Inventory, get_inventory

from backend.activity import Activity, activity, choose_repository

from backend.telemetry import router as telemetry_router

VERSION = "0.4.0"
ROOT = Path(__file__).resolve().parent
app = FastAPI(title="LKNZMZD Control Center", version=VERSION)
app.include_router(telemetry_router)


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    name: Annotated[str, Field(min_length=1, max_length=100)]
    category: Annotated[str, Field(min_length=1, max_length=100)]
    description: Annotated[str, Field(max_length=500)]


class ProjectView(Project):
    health: Literal["unmonitored"] = "unmonitored"


class Registry(BaseModel):
    source: Literal["example", "local"]
    projects: list[ProjectView]


def load_registry(root: Path = ROOT) -> Registry:
    local = root / "projects.local.json"
    source = "local" if local.exists() else "example"
    path = local if source == "local" else root / "projects.example.json"
    projects = TypeAdapter(list[Project]).validate_python(
        json.loads(path.read_text(encoding="utf-8"))
    )
    if len({project.id for project in projects}) != len(projects):
        raise ValueError("Duplicate project identifiers")
    return Registry(
        source=source,
        projects=[ProjectView(**project.model_dump()) for project in projects],
    )


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "control-center", "version": VERSION}


@app.get("/api/projects", response_model=Registry)
def projects():
    try:
        return load_registry()
    except (OSError, ValueError, ValidationError) as exc:
        raise HTTPException(status_code=503, detail="Project registry unavailable") from exc


@app.get("/api/github/repositories", response_model=Inventory)
def github_repositories():
    return get_inventory()


@app.get("/api/github/repositories/{name}/activity", response_model=Activity)
def github_activity(name: str):
    current = get_inventory()
    if current.status == "disabled":
        raise HTTPException(status_code=403, detail="Public GitHub integration disabled")
    if current.status not in ("fresh", "stale") or current.snapshot is None:
        raise HTTPException(status_code=503, detail="Repository inventory unavailable")
    repo = choose_repository(current, name)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not present in the public inventory snapshot")
    return activity.get(repo, current.status)
