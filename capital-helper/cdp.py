"""A small Chrome debugger connection to a browser that is already open."""

from __future__ import annotations

import json
import time
import urllib.request

from websocket import create_connection


def browser_url(endpoint: str) -> str:
    """AdsPower gives the websocket address directly. Linken gives the debug port."""
    if endpoint.startswith(("ws://", "wss://")):
        return endpoint
    with urllib.request.urlopen(endpoint.rstrip("/") + "/json/version", timeout=5) as response:
        return str(json.loads(response.read().decode())["webSocketDebuggerUrl"])


def value(result: dict):
    problem = result.get("exceptionDetails")
    if problem:
        raise RuntimeError(str((problem.get("exception") or {}).get("description") or problem.get("text") or "The page script failed.")[:180])
    return (result.get("result") or {}).get("value")


class Connection:
    def __init__(self, url: str):
        # Chrome refuses the connection when an Origin header is sent.
        self.ws = create_connection(url, timeout=95, suppress_origin=True)
        self.last_id = 0

    def call(self, method: str, params: dict | None = None, session_id: str | None = None, timeout: float = 15) -> dict:
        self.last_id += 1
        message = {"id": self.last_id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        self.ws.send(json.dumps(message))
        end = time.time() + timeout
        while time.time() < end:
            self.ws.settimeout(max(0.1, end - time.time()))
            reply = json.loads(self.ws.recv())
            if reply.get("id") != self.last_id:
                continue
            if reply.get("error"):
                raise RuntimeError(str(reply["error"].get("message") or reply["error"])[:180])
            return reply.get("result") or {}
        raise RuntimeError("The browser did not answer in time.")

    def close(self) -> None:
        self.ws.close()
