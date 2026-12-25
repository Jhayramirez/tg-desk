"""Run Telegram browser jobs in a child process."""

from __future__ import annotations

import telegram


def execute_browser_job(payload: dict) -> dict:
    kind = str(payload.get("kind") or "")
    endpoint = str(payload.get("endpoint") or "")
    lead = payload.get("lead") or {}
    try:
        if kind == "inspect":
            return {"ok": True, "data": telegram.inspect(endpoint)}
        if kind == "resolve":
            return {"ok": True, "data": telegram.resolve_username(endpoint, lead)}
        if kind == "send":
            telegram.send_opener(endpoint, lead, payload.get("messages") or [], payload.get("parts") or [], payload.get("resolved"))
            return {"ok": True, "data": {}}
        if kind == "replies":
            return {"ok": True, "data": telegram.find_replies(endpoint, payload.get("leads") or [])}
        return {"ok": False, "error": "error", "detail": "Unknown browser job."}
    except telegram.LeadSkipped as exc:
        return {"ok": False, "error": "skipped", "detail": str(exc)[:180], "chatted": exc.chatted, "country": exc.country}
    except telegram.UserNotFound as exc:
        return {"ok": False, "error": "not_found", "detail": str(exc)[:180]}
    except telegram.WorkerNotReady as exc:
        return {"ok": False, "error": "worker", "detail": str(exc)[:180]}
    except telegram.FloodWait as exc:
        return {"ok": False, "error": "flood_wait", "detail": str(exc)[:180], "seconds": int(exc.seconds)}
    except telegram.PeerFlood as exc:
        return {"ok": False, "error": "peer_flood", "detail": str(exc)[:180]}
    except Exception as exc:
        return {"ok": False, "error": "error", "detail": str(exc)[:180]}


def worker_loop(job_queue, result_queue) -> None:
    while True:
        item = job_queue.get()
        if item is None:
            break
        job_id, payload = item
        try:
            result_queue.put((job_id, execute_browser_job(payload or {})))
        except Exception as exc:
            result_queue.put((job_id, {"ok": False, "error": "error", "detail": str(exc)[:180]}))
