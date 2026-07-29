"""Web UI backend.

Starlette rather than FastAPI to keep the dependency list short. Screening streams
its progress over Server-Sent Events so the coordinator watches findings resolve
one criterion at a time instead of staring at a spinner -- with three trials and
roughly six criteria each, a patient is about twenty model calls.
"""

from __future__ import annotations

import asyncio
import json
import traceback
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from . import config, extract_criteria, screen as screening, store
from .models import EligibilityStatus, Trial, roll_up


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


# --- trials ------------------------------------------------------------------


def _trial_payload(trial: Trial) -> dict:
    data = trial.model_dump(mode="json")
    data["criteria_count"] = len(trial.criteria())
    return data


async def list_trials(request: Request) -> JSONResponse:
    return JSONResponse([_trial_payload(t) for t in extract_criteria.load_all_trials()])


async def toggle_trial(request: Request) -> JSONResponse:
    trial_id = request.path_params["trial_id"]
    body = await request.json()
    try:
        trial = extract_criteria.set_active(trial_id, bool(body.get("active", True)))
    except FileNotFoundError:
        return JSONResponse({"error": f"Unknown trial {trial_id}"}, status_code=404)
    return JSONResponse(_trial_payload(trial))


async def upload_trial(request: Request) -> StreamingResponse:
    """Protocol PDF -> criteria. Streams progress; extraction takes a while."""
    form = await request.form()
    upload = form.get("file")
    if upload is None:
        return JSONResponse({"error": "No file provided"}, status_code=400)

    filename = upload.filename or "protocol.pdf"
    content = await upload.read()

    async def stream():
        yield _sse("status", {"message": f"Saving {filename}"})
        try:
            path = store.save_protocol(filename, content)
            yield _sse(
                "status",
                {
                    "message": "Extracting criteria with "
                    f"{config.PROFILES['extraction'].model} — this runs once per "
                    "protocol version and takes a minute or two"
                },
            )
            criteria = await asyncio.to_thread(extract_criteria.extract_from_pdf, path)
            yield _sse(
                "status",
                {"message": f"Extracted {criteria.trial_id}; validating and saving"},
            )
            extract_criteria.save(criteria)
            trial = extract_criteria.load_trial(criteria.trial_id)
            yield _sse("done", {"trial": _trial_payload(trial)})
        except Exception as exc:
            traceback.print_exc()
            yield _sse("error", {"message": str(exc)})

    return StreamingResponse(stream(), media_type="text/event-stream")


# --- patients ----------------------------------------------------------------


async def list_patients(request: Request) -> JSONResponse:
    return JSONResponse([r.summary() for r in store.list_patients()])


async def get_patient(request: Request) -> JSONResponse:
    record = store.read(request.path_params["key"])
    if record is None:
        return JSONResponse({"error": "Unknown patient"}, status_code=404)
    return JSONResponse(
        {
            **record.summary(),
            "facts": record.facts.model_dump(mode="json") if record.facts else None,
            "reports": [r.model_dump(mode="json") for r in record.reports],
        }
    )


async def delete_patient(request: Request) -> JSONResponse:
    store.delete(request.path_params["key"])
    return JSONResponse({"ok": True})


async def upload_patient(request: Request) -> StreamingResponse:
    """Note PDF -> parse -> screen every active trial, streaming each finding."""
    form = await request.form()
    upload = form.get("file")
    if upload is None:
        return JSONResponse({"error": "No file provided"}, status_code=400)

    filename = upload.filename or "note.pdf"
    content = await upload.read()

    async def stream():
        key = store.save_note(filename, content)
        record = store.read(key)
        assert record is not None
        yield _sse("saved", {"key": key, "note_filename": filename})

        trials = extract_criteria.load_active_trials()
        if not trials:
            record.error = "No active trials. Upload a protocol first."
            store.write(record)
            yield _sse("error", {"message": record.error})
            return

        try:
            yield _sse("status", {"message": "Reading the progress note"})
            facts = await asyncio.to_thread(screening.parse_note, record.note_path)
            record.facts = facts
            store.write(record)
            yield _sse("facts", {"facts": facts.model_dump(mode="json")})

            total = sum(len(t.criteria()) for t in trials)
            completed = 0

            for trial in trials:
                yield _sse(
                    "trial_start",
                    {
                        "trial_id": trial.trial_id,
                        "trial_name": trial.trial_name,
                        "criteria_count": len(trial.criteria()),
                    },
                )

                # Adjudicate this trial's criteria concurrently, but surface each
                # finding the moment it lands so the UI fills in progressively.
                queue: asyncio.Queue = asyncio.Queue()
                criteria = trial.criteria()

                async def adjudicate(criterion):
                    finding = await asyncio.to_thread(
                        screening.adjudicate_criterion, criterion, facts, trial
                    )
                    await queue.put(finding)
                    return finding

                tasks = [asyncio.create_task(adjudicate(c)) for c in criteria]
                findings = []
                for _ in criteria:
                    finding = await queue.get()
                    findings.append(finding)
                    completed += 1
                    yield _sse(
                        "finding",
                        {
                            "trial_id": trial.trial_id,
                            "finding": finding.model_dump(mode="json"),
                            "label": finding.display_label(),
                            "progress": {"completed": completed, "total": total},
                        },
                    )
                await asyncio.gather(*tasks)

                # Restore protocol order; concurrency resolved them out of order.
                order = {c.id: i for i, c in enumerate(criteria)}
                findings.sort(key=lambda f: order.get(f.criterion_id, 999))

                report = screening.build_report(facts, trial, findings)
                record.reports.append(report)
                store.write(record)
                yield _sse(
                    "trial_done",
                    {
                        "trial_id": trial.trial_id,
                        "report": report.model_dump(mode="json"),
                    },
                )

            yield _sse("done", {"summary": record.summary()})
        except Exception as exc:
            traceback.print_exc()
            record.error = str(exc)
            store.write(record)
            yield _sse("error", {"message": str(exc)})

    return StreamingResponse(stream(), media_type="text/event-stream")


async def rescreen(request: Request) -> StreamingResponse:
    """Re-run an existing patient against all active trials.

    Needed whenever a new trial is added: existing patients were screened against
    the trials that existed at the time, and eligibility for a new registry has to
    be computed, not assumed.
    """
    key = request.path_params["key"]
    record = store.read(key)
    if record is None or not record.note_path.exists():
        return JSONResponse({"error": "Unknown patient"}, status_code=404)

    async def stream():
        trials = extract_criteria.load_active_trials()
        try:
            facts = record.facts
            if facts is None:
                yield _sse("status", {"message": "Reading the progress note"})
                facts = await asyncio.to_thread(screening.parse_note, record.note_path)
                record.facts = facts

            record.reports = []
            store.write(record)

            for trial in trials:
                yield _sse(
                    "trial_start",
                    {
                        "trial_id": trial.trial_id,
                        "trial_name": trial.trial_name,
                        "criteria_count": len(trial.criteria()),
                    },
                )
                report = await asyncio.to_thread(screening.screen, facts, trial)
                record.reports.append(report)
                store.write(record)
                yield _sse(
                    "trial_done",
                    {"trial_id": trial.trial_id, "report": report.model_dump(mode="json")},
                )
            yield _sse("done", {"summary": record.summary()})
        except Exception as exc:
            traceback.print_exc()
            yield _sse("error", {"message": str(exc)})

    return StreamingResponse(stream(), media_type="text/event-stream")


# --- dashboard ---------------------------------------------------------------


async def overview(request: Request) -> JSONResponse:
    trials = extract_criteria.load_all_trials()
    patients = store.list_patients()

    counts = {s.value: 0 for s in EligibilityStatus}
    for record in patients:
        for report in record.reports:
            counts[report.status.value] += 1

    return JSONResponse(
        {
            "trials_total": len(trials),
            "trials_active": sum(1 for t in trials if t.active),
            "patients": len(patients),
            "counts": counts,
            "models": {
                name: {"model": p.model, "effort": p.effort}
                for name, p in config.PROFILES.items()
            },
        }
    )


async def index(request: Request) -> FileResponse:
    return FileResponse(config.WEB_DIR / "index.html")


routes = [
    Route("/", index),
    Route("/api/overview", overview),
    Route("/api/trials", list_trials),
    Route("/api/trials/upload", upload_trial, methods=["POST"]),
    Route("/api/trials/{trial_id}/active", toggle_trial, methods=["POST"]),
    Route("/api/patients", list_patients),
    Route("/api/patients/upload", upload_patient, methods=["POST"]),
    Route("/api/patients/{key}", get_patient),
    Route("/api/patients/{key}/delete", delete_patient, methods=["POST"]),
    Route("/api/patients/{key}/rescreen", rescreen, methods=["POST"]),
]

app = Starlette(routes=routes, on_startup=[config.ensure_dirs])


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    import uvicorn

    uvicorn.run(app, host=host, port=port, log_level="info")
