"""A tiny local web UI over the same database. Standard library only.

Run it from the project folder:

    uv run --no-sync python tools/web_ui.py
    # then open http://127.0.0.1:8000

No Flask, no build step. It binds to 127.0.0.1 only: a local demo, not a
production service. The same store/runner functions as the CLI do the work.

Flags:
    --port 8000     change the port
    --no-browser    do not open a browser automatically
    --selftest      start, call the API once, stop
"""

from __future__ import annotations

import json
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from refund_agent import fake_payment, store
from refund_agent.console import safe_streams
from refund_agent.runner import parse_case_id, run_local
from refund_agent.steps import expected_outcome, list_cases, money
from refund_agent.sweeper import sweep

HTML_PATH = Path(__file__).with_name("web_ui.html")


def page() -> str:
    """Read the page on each request, so an edit shows up on refresh."""
    return HTML_PATH.read_text(encoding="utf-8")

JOB_LOCK = threading.Lock()
JOB = {"running": False, "done": 0, "total": 0, "message": ""}


def _iso(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else ""


def state() -> dict:
    """Everything the page renders, in one call."""
    runs = store.list_runs(limit=500)
    by_case = {run["case_id"]: run for run in runs}

    cases = []
    for case in list_cases():
        case_id = f"case_{case['ticket_id']}_{case['order_id']}"
        run = by_case.get(case_id)
        cases.append(
            {
                "ticket_id": case["ticket_id"],
                "order_id": case["order_id"],
                "subject": case["subject"],
                "amount": money(case["amount_cents"]),
                "issue": case["issue"],
                "days": case["days_since_purchase"],
                "expected": expected_outcome(case),
                "status": run["status"] if run else "not run",
                "run_id": run["id"] if run else None,
            }
        )

    with JOB_LOCK:
        job = dict(JOB)

    return {
        "cases": cases,
        "runs": [
            {
                "id": run["id"],
                "case_id": run["case_id"],
                "status": run["status"],
                "updated": _iso(run["updated_at"]),
            }
            for run in runs
        ],
        "pending": [
            {
                "run_id": row["run_id"],
                "case_id": row["case_id"],
                "amount": money(row["amount_cents"]),
            }
            for row in store.pending_approvals()
        ],
        "refunds": [
            {
                "key": row["key"],
                "amount": money(row["amount_cents"]),
                "status": row["status"],
                "created": _iso(row["created_at"]),
            }
            for row in fake_payment.list_refunds()
        ],
        "job": job,
    }


def decide(run_id: int, decision: str) -> bool:
    """Record a human decision, then resume the run if approved."""
    if not store.decide_approval(run_id, decision, decided_by="web"):
        return False
    if decision == "approved":
        run = store.get_run(run_id)
        assert run is not None
        ticket_id, order_id = parse_case_id(run["case_id"])
        run_local(ticket_id, order_id)
    return True


def start_run_all() -> None:
    """Run every case in the background; the page polls the job banner."""
    with JOB_LOCK:
        if JOB["running"]:
            return
        JOB.update(running=True, done=0, total=len(list_cases()), message="starting")
    threading.Thread(target=_run_all, daemon=True).start()


def _run_all() -> None:
    cases = list_cases()
    total = len(cases)
    errors = 0
    for index, case in enumerate(cases, start=1):
        with JOB_LOCK:
            JOB["message"] = f"running {case['ticket_id']} {case['order_id']}"
        try:
            run_local(case["ticket_id"], case["order_id"])
        except Exception:
            errors += 1
        with JOB_LOCK:
            JOB["done"] = index
    with JOB_LOCK:
        JOB.update(
            running=False,
            message=f"done: {total} case(s), {errors} error(s)",
        )


class Handler(BaseHTTPRequestHandler):
    server_version = "refund-agent-demo/1.0"

    def log_message(self, format, *args) -> None:  # keep the console quiet
        pass

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: dict, status: int = 200) -> None:
        self._send(
            json.dumps(data).encode("utf-8"),
            "application/json; charset=utf-8",
            status,
        )

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            self._send(page().encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._json(state())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        try:
            body = self._body()
            if path == "/api/run":
                run_local(str(body["ticket_id"]), str(body["order_id"]))
                self._json({"ok": True})
            elif path == "/api/run_all":
                start_run_all()
                self._json({"ok": True})
            elif path == "/api/approve":
                self._json({"ok": decide(int(body["run_id"]), "approved")})
            elif path == "/api/reject":
                self._json({"ok": decide(int(body["run_id"]), "rejected")})
            elif path == "/api/reset":
                store.reset_demo()
                self._json({"ok": True})
            elif path == "/api/sweep":
                self._json({"ok": True, "resumed": sweep()})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as exc:  # the page shows this text to the user
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def selftest() -> None:
    server = make_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as response:
            assert response.status == 200
            assert b"refund-agent" in response.read()

        with urllib.request.urlopen(base + "/api/state") as response:
            data = json.loads(response.read())
        assert len(data["cases"]) == len(list_cases())

        request = urllib.request.Request(
            base + "/api/sweep",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 200

        print(f"selftest ok: {len(data['cases'])} cases, {len(data['runs'])} runs")
    finally:
        server.shutdown()
        server.server_close()


def main() -> None:
    safe_streams()

    if "--selftest" in sys.argv:
        selftest()
        return

    port = 8000
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])

    server = make_server(port)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"refund-agent web UI: {url}")
    print("Ctrl+C to stop")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
