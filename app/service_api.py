"""
REST endpoints over SortSenseEngine: everything a frontend needs.

    GET    /status                     running state, counters, folders
    POST   /watch/start | /watch/stop
    POST   /organize-existing          file what is already in the watched folders
    GET    /settings                   PATCH to change; saved for the next launch
    GET    /rules                      POST {"instruction": "..."}; PATCH and DELETE /rules/{id}
    GET    /review                     files waiting for a decision
    POST   /review/{id}/approve        optional {"name": ..., "destination": ...}
    POST   /review/{id}/reject
    GET    /history                    POST /history/{id}/undo

These endpoints move files, so they are for this computer only: requests naming another host
(DNS rebinding) or sent by a web page from another site are refused (see LocalOnly).
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.config import ENV_NAMES, settings
from app.engine import SortSenseEngine
from app.proposals import APPROVED, EXECUTED, FAILED, PENDING, Proposal

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

_engine_lock = threading.Lock()


def _hostname(value: str) -> str | None:
    try:
        return urlsplit(value).hostname
    except ValueError:
        return None


class LocalOnly:
    """ASGI middleware refusing requests that another website could have caused."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            origin = headers.get("origin")
            allowed = _hostname("//" + headers.get("host", "")) in LOCAL_HOSTS and (
                origin is None or _hostname(origin) in LOCAL_HOSTS)
            if not allowed:
                if scope["type"] == "http":
                    await JSONResponse({"detail": "Only available on this computer."}, 403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def get_engine(request: Request) -> SortSenseEngine:
    """The engine set by whoever runs the server, or one created on first use (not watching)."""
    state = request.app.state
    with _engine_lock:
        if getattr(state, "engine", None) is None:
            state.engine = SortSenseEngine()
        return state.engine


router = APIRouter()
Engine = Depends(get_engine)


class SettingsChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enable_ai: bool | None = None
    auto_organize: bool | None = None
    ocr: bool | None = None
    ollama_host: str | None = None
    gemma_model: str | None = None
    confidence_threshold: float | None = None
    sorted_base_dir: str | None = None
    watch_dirs: list[str] | None = Field(default=None, description="Full folder paths; null: detect automatically")


class NewRule(BaseModel):
    instruction: str = Field(min_length=1, max_length=2000)


class RuleChange(BaseModel):
    enabled: bool


class Decision(BaseModel):
    name: str | None = None
    destination: str | None = None


def _proposal(p: Proposal) -> dict:
    return {
        "id": p.id, "status": p.status, "original_name": p.original_name, "source": str(p.source_path),
        "proposed_name": p.proposed_name, "category": p.category,
        "destination": str(p.destination_dir) if p.destination_dir else None,
        "confidence": round(p.confidence, 3), "engine": p.engine, "rule": p.rule.rule_name if p.rule else None,
        "evidence": p.evidence, "warnings": p.warnings, "error": p.error,
        "moved_to": str(p.executed_path) if p.executed_path else None, "operation_id": p.operation_id,
    }


def _settings() -> dict:
    return {
        "enable_ai": settings.enable_ai, "auto_organize": settings.auto_organize, "ocr": settings.ocr,
        "ollama_host": settings.ollama_host, "gemma_model": settings.gemma_model,
        "confidence_threshold": settings.confidence_threshold, "sorted_base_dir": str(settings.sorted_base_dir),
        "watch_dirs": sorted(str(d) for d in settings.watched_dirs),
        "set_by_environment": {n: v for n in ENV_NAMES if (v := settings.env_override(n))},
    }


@router.get("/status")
def status(engine: SortSenseEngine = Engine) -> dict:
    counts = engine.proposals.counts()
    return {"running": engine.running, "waiting_for_review": counts[PENDING] + counts[APPROVED] + counts[FAILED],
            "moved": counts[EXECUTED], "rules": len(engine.rules.get_all_rules()),
            "sorted_base_dir": str(engine.base_dir), "watch_dirs": sorted(str(d) for d in engine.watch_dirs)}


@router.post("/watch/start")
def start(engine: SortSenseEngine = Engine) -> dict:
    engine.start()
    return {"running": engine.running}


@router.post("/watch/stop")
def stop(engine: SortSenseEngine = Engine) -> dict:
    engine.stop()
    return {"running": engine.running}


@router.post("/organize-existing", status_code=202)
def organize_existing(engine: SortSenseEngine = Engine) -> dict:
    return {"queued": engine.organize_existing()}


@router.get("/settings")
def read_settings() -> dict:
    return _settings()


@router.patch("/settings")
async def change_settings(change: SettingsChange, engine: SortSenseEngine = Engine) -> dict:
    values = change.model_dump(exclude_unset=True)
    for name, value in values.items():
        if value is None and name != "watch_dirs":
            raise HTTPException(422, f"{name} must not be null")

    def apply() -> None:
        settings.save(**values)
        engine.apply_settings()

    try:
        await run_in_threadpool(apply)
    except ValueError as exc:
        raise HTTPException(422, _reason(exc)) from exc
    return _settings()


def _reason(exc: ValueError) -> str:
    errors = getattr(exc, "errors", None)
    return "; ".join(e["msg"] for e in errors()) if callable(errors) else str(exc)


@router.get("/rules")
def rules(engine: SortSenseEngine = Engine) -> list[dict]:
    return [r.model_dump(mode="json") for r in engine.rules.get_all_rules()]


@router.post("/rules", status_code=201)
def add_rule(new: NewRule, engine: SortSenseEngine = Engine) -> dict:
    """422 with a question for the user when the sentence is unclear."""
    rule, question = engine.add_instruction(new.instruction)
    if rule is None:
        raise HTTPException(422, question)
    return rule.model_dump(mode="json")


@router.patch("/rules/{rule_id}")
def change_rule(rule_id: str, change: RuleChange, engine: SortSenseEngine = Engine) -> dict:
    if not engine.rules.set_rule_enabled(rule_id, change.enabled):
        raise HTTPException(404, "No such rule.")
    return engine.rules.get_rule(rule_id).model_dump(mode="json")


@router.delete("/rules/{rule_id}", status_code=204)
def delete_rule(rule_id: str, engine: SortSenseEngine = Engine) -> None:
    if not engine.rules.delete_rule(rule_id):
        raise HTTPException(404, "No such rule.")


@router.get("/review")
def review(engine: SortSenseEngine = Engine) -> list[dict]:
    return [_proposal(p) for p in engine.proposals.items() if p.status in (PENDING, APPROVED, FAILED)]


@router.post("/review/{proposal_id}/approve")
def approve(proposal_id: int, decision: Decision | None = None, engine: SortSenseEngine = Engine) -> dict:
    """Apply the user's edits, then move the file. A failed move is reported as 409."""
    queue = engine.proposals
    try:
        if decision and decision.destination is not None:
            if not Path(decision.destination).expanduser().is_absolute():
                raise ValueError("destination must be a full folder path")
            queue.set_destination(proposal_id, decision.destination)
        if decision and decision.name is not None:
            queue.set_name(proposal_id, decision.name)
        queue.approve(proposal_id)
    except KeyError as exc:
        raise HTTPException(404, "No such file in the review queue.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    queue.execute_approved([proposal_id])
    engine.save_queue()
    proposal = queue.get(proposal_id)
    if proposal.status == FAILED:
        raise HTTPException(409, proposal.error)
    return _proposal(proposal)


@router.post("/review/{proposal_id}/reject")
def reject(proposal_id: int, engine: SortSenseEngine = Engine) -> dict:
    try:
        proposal = engine.proposals.reject(proposal_id)
    except KeyError as exc:
        raise HTTPException(404, "No such file in the review queue.") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    engine.save_queue()
    return _proposal(proposal)


@router.get("/history")
def history(limit: int = 50, engine: SortSenseEngine = Engine) -> list[dict]:
    return [r.model_dump(mode="json") for r in engine.history.get_records(limit=max(1, min(limit, 500)))]


@router.post("/history/{operation_id}/undo")
def undo(operation_id: str, engine: SortSenseEngine = Engine) -> dict:
    if engine.history.get_record(operation_id) is None:
        raise HTTPException(404, "No such operation.")
    ok, message = engine.undo(operation_id)
    if not ok:
        raise HTTPException(409, message)
    return {"message": message}
