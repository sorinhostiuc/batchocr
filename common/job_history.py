"""Shared BatchOCR job history and active-job state."""

from __future__ import annotations

import json
import csv
from datetime import datetime
from pathlib import Path

from .runtime_paths import runtime_path, write_json_atomic
from .settings_security import strip_sensitive_settings

HISTORY_LIMIT = 100


HISTORY_PATH = runtime_path("job_history.json")
ACTIVE_JOB_PATH = runtime_path("active_job.json")
EXPORT_DIR = runtime_path("job_history_exports")


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def new_job_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _read_json(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return fallback


def _write_json(path: Path, data) -> None:
    write_json_atomic(path, data)


def read_active_job() -> dict | None:
    data = _read_json(ACTIVE_JOB_PATH, None)
    if not isinstance(data, dict):
        return None
    safe_data = strip_sensitive_settings(data)
    if safe_data != data:
        _write_json(ACTIVE_JOB_PATH, safe_data)
    return safe_data


def write_active_job(job: dict | None) -> None:
    if not job:
        clear_active_job()
        return
    _write_json(ACTIVE_JOB_PATH, strip_sensitive_settings(job))


def clear_active_job() -> None:
    try:
        ACTIVE_JOB_PATH.unlink()
    except FileNotFoundError:
        pass
    except Exception:
        pass


def list_history(limit: int = 20) -> list[dict]:
    data = _read_json(HISTORY_PATH, [])
    if not isinstance(data, list):
        return []
    try:
        n = max(1, min(HISTORY_LIMIT, int(limit)))
    except Exception:
        n = 20
    jobs = [item for item in data if isinstance(item, dict)]
    safe_jobs = strip_sensitive_settings(jobs)
    if safe_jobs != jobs:
        _write_json(HISTORY_PATH, safe_jobs[:HISTORY_LIMIT])
    return safe_jobs[:n]


def append_history(job: dict) -> None:
    if not isinstance(job, dict):
        return
    data = _read_json(HISTORY_PATH, [])
    if not isinstance(data, list):
        data = []
    else:
        data = strip_sensitive_settings(data)
    job_id = str(job.get("id", ""))
    if job_id:
        data = [item for item in data if not (isinstance(item, dict) and str(item.get("id", "")) == job_id)]
    data.insert(0, strip_sensitive_settings(job))
    _write_json(HISTORY_PATH, data[:HISTORY_LIMIT])


def find_job(job_id: str) -> dict | None:
    needle = str(job_id or "")
    active = read_active_job()
    if active and str(active.get("id", "")) == needle:
        return active
    for job in list_history(HISTORY_LIMIT):
        if str(job.get("id", "")) == needle:
            return job
    return None


def clear_history() -> None:
    _write_json(HISTORY_PATH, [])


def snapshot_jobs(include_active: bool = True) -> list[dict]:
    jobs = list_history(HISTORY_LIMIT)
    if include_active:
        active = read_active_job()
        if active and (not jobs or str(jobs[0].get("id", "")) != str(active.get("id", ""))):
            jobs = [active] + jobs
    return jobs


def _job_duration_seconds(job: dict) -> float | None:
    started = str(job.get("started_at", "") or "")
    ended = str(job.get("ended_at", "") or "")
    if not started or not ended:
        return None
    try:
        start_dt = datetime.fromisoformat(started)
        end_dt = datetime.fromisoformat(ended)
    except Exception:
        return None
    return max(0.0, (end_dt - start_dt).total_seconds())


def export_jobs_json(path: Path | None = None, include_active: bool = True) -> Path:
    jobs = snapshot_jobs(include_active=include_active)
    target = path or (EXPORT_DIR / f"job_history_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
    payload = {
        "generated_at": now_iso(),
        "count": len(jobs),
        "jobs": jobs,
    }
    _write_json(target, payload)
    return target


def export_jobs_csv(path: Path | None = None, include_active: bool = True) -> Path:
    jobs = snapshot_jobs(include_active=include_active)
    target = path or (EXPORT_DIR / f"job_history_{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv")
    target.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "job_id", "job_status", "started_at", "ended_at", "duration_seconds",
        "engine", "ocr_languages", "source_dirs", "dest_dir", "formats",
        "input_kinds", "total", "done", "completed", "skipped", "empty", "failed",
        "file_index", "file_path", "file_name", "file_status", "lines", "error",
    ]
    with target.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for job in jobs:
            counts = job.get("counts") or {}
            settings = job.get("settings") or {}
            duration = _job_duration_seconds(job)
            base_row = {
                "job_id": job.get("id", ""),
                "job_status": job.get("status", ""),
                "started_at": job.get("started_at", ""),
                "ended_at": job.get("ended_at", ""),
                "duration_seconds": "" if duration is None else round(duration or 0.0, 3),
                "engine": settings.get("engine", ""),
                "ocr_languages": settings.get("ocrLanguages", ""),
                "source_dirs": " | ".join(job.get("source_dirs") or []),
                "dest_dir": job.get("dest_dir", ""),
                "formats": " | ".join(settings.get("formats") or []),
                "input_kinds": " | ".join(settings.get("inputKinds") or []),
                "total": job.get("total", ""),
                "done": job.get("done", ""),
                "completed": counts.get("completed", ""),
                "skipped": counts.get("skipped", ""),
                "empty": counts.get("empty", ""),
                "failed": counts.get("failed", ""),
                "file_index": "",
                "file_path": "",
                "file_name": "",
                "file_status": "",
                "lines": "",
                "error": "",
            }
            files = job.get("files") or []
            if not files:
                writer.writerow(base_row)
                continue
            for file in files:
                row = dict(base_row)
                row.update({
                    "file_index": file.get("index", ""),
                    "file_path": file.get("path", ""),
                    "file_name": file.get("name", ""),
                    "file_status": file.get("status", ""),
                    "lines": file.get("lines", ""),
                    "error": file.get("error", ""),
                })
                writer.writerow(row)
    return target
