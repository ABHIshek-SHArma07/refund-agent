"""A small Tkinter window over the same database. No new logic lives here.

Run it from the project folder:

    uv run --no-sync python tools/demo_gui.py

Two tabs:

- **Cases**: all built-in demo cases, the policy's expected outcome, and the
  status of their last run. Select one and press *Run selected*, or run them all.
- **Runs**: every run, its events, and the fake provider's refunds. Approve or
  reject a parked run.

Approve/Reject/Run call the same functions as the CLI. Work happens on a
background thread, so the window stays responsive while a case runs.

Add --smoke to open and close it once (a quick import/layout check).
"""

from __future__ import annotations

import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from refund_agent import fake_payment, store
from refund_agent.runner import parse_case_id, run_local
from refund_agent.steps import (
    AUTO_LIMIT_CENTS,
    HUMAN_LIMIT_CENTS,
    POLICY_WINDOW_DAYS,
    list_cases,
    money,
)
from refund_agent.sweeper import sweep

REFRESH_MS = 4000
PENDING = "pending_approval"


def expected_outcome(case: dict) -> str:
    """The policy's expectation, derived from the same facts and limits."""
    if case["amount_cents"] > HUMAN_LIMIT_CENTS:
        return "escalate -> parks"
    if case["issue"] != "damaged":
        return "deny (not covered)"
    if case["days_since_purchase"] > POLICY_WINDOW_DAYS:
        return "deny (outside window)"
    if case["amount_cents"] > AUTO_LIMIT_CENTS:
        return "refund -> parks"
    return "refund -> auto"


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("refund-agent demo")
        root.geometry("1180x720")
        root.minsize(940, 580)

        self.status = tk.StringVar(value="ready")
        self._busy = False
        self._messages: queue.Queue = queue.Queue()
        self._cases: dict[str, dict] = {}

        self._build()
        self.refresh()
        self.root.after(REFRESH_MS, self._auto_refresh)

    # --- layout ---------------------------------------------------------

    def _build(self) -> None:
        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="refund-agent", font=("Segoe UI", 16, "bold")).pack(side="left")
        self.summary = ttk.Label(top, text="")
        self.summary.pack(side="left", padx=16)

        self.refresh_btn = ttk.Button(top, text="Refresh", command=self.refresh)
        self.refresh_btn.pack(side="right")
        self.sweep_btn = ttk.Button(top, text="Sweep", command=self.on_sweep)
        self.sweep_btn.pack(side="right", padx=6)
        self.reject_btn = ttk.Button(
            top, text="Reject", state="disabled", command=lambda: self.on_decide("rejected")
        )
        self.reject_btn.pack(side="right", padx=6)
        self.approve_btn = ttk.Button(
            top, text="Approve", state="disabled", command=lambda: self.on_decide("approved")
        )
        self.approve_btn.pack(side="right")

        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        cases_tab = ttk.Frame(notebook)
        runs_tab = ttk.Frame(notebook)
        notebook.add(cases_tab, text="Cases")
        notebook.add(runs_tab, text="Runs")

        self._build_cases(cases_tab)
        self._build_runs(runs_tab)

        ttk.Label(
            self.root,
            text="Approve = a human outranks the model. Reject = close it with no refund.",
            padding=(10, 3),
        ).pack(fill="x")
        ttk.Label(self.root, textvariable=self.status, padding=(10, 3)).pack(fill="x")

    def _build_cases(self, parent: ttk.Frame) -> None:
        ttk.Label(
            parent, text="Every built-in case. Double-click one to run it."
        ).pack(anchor="w", padx=6, pady=(6, 2))

        self.case_detail = tk.StringVar(value="Select a case to see its ticket text.")
        ttk.Label(parent, textvariable=self.case_detail, wraplength=1000).pack(
            anchor="w", padx=6, pady=(0, 4)
        )

        columns = ("ticket", "order", "amount", "issue", "days", "expected", "status")
        self.cases = ttk.Treeview(parent, columns=columns, show="headings", selectmode="browse")
        for column, width in (
            ("ticket", 80),
            ("order", 90),
            ("amount", 90),
            ("issue", 130),
            ("days", 60),
            ("expected", 210),
            ("status", 180),
        ):
            self.cases.heading(column, text=column)
            self.cases.column(column, width=width, anchor="w")
        self.cases.pack(fill="both", expand=True, padx=6)
        for tag, color in (
            ("pending", "#fff3c4"),
            ("done", "#e3f4e6"),
            ("failed", "#fbe3e5"),
        ):
            self.cases.tag_configure(tag, background=color)
        self.cases.bind("<Double-1>", lambda _event: self.on_run_selected())
        self.cases.bind("<<TreeviewSelect>>", self.on_case_select)

        bar = ttk.Frame(parent)
        bar.pack(fill="x", padx=6, pady=6)
        self.run_btn = ttk.Button(bar, text="Run selected", command=self.on_run_selected)
        self.run_btn.pack(side="left")
        self.run_all_btn = ttk.Button(
            bar, text=f"Run all {len(list_cases())}", command=self.on_run_all
        )
        self.run_all_btn.pack(side="left", padx=6)
        self.reset_btn = ttk.Button(bar, text="Reset board", command=self.on_reset)
        self.reset_btn.pack(side="right")

    def _build_runs(self, parent: ttk.Frame) -> None:
        body = ttk.PanedWindow(parent, orient="horizontal")
        body.pack(fill="both", expand=True, padx=6, pady=6)

        left = ttk.Frame(body)
        right = ttk.Frame(body)
        body.add(left, weight=3)
        body.add(right, weight=2)

        ttk.Label(left, text="Runs").pack(anchor="w")
        self.runs = ttk.Treeview(
            left,
            columns=("id", "case", "status", "updated"),
            show="headings",
            selectmode="browse",
        )
        for column, width in (
            ("id", 60),
            ("case", 230),
            ("status", 160),
            ("updated", 160),
        ):
            self.runs.heading(column, text=column)
            self.runs.column(column, width=width, anchor="w")
        self.runs.pack(fill="both", expand=True)
        for tag, color in (
            ("pending", "#fff3c4"),
            ("done", "#e3f4e6"),
            ("failed", "#fbe3e5"),
        ):
            self.runs.tag_configure(tag, background=color)
        self.runs.bind("<<TreeviewSelect>>", lambda _event: self.on_select())

        ttk.Label(right, text="Selected run").pack(anchor="w")
        self.events = tk.Text(
            right, height=12, wrap="word", state="disabled", font=("Consolas", 9)
        )
        self.events.pack(fill="both", expand=True)

        ttk.Label(right, text="Provider refunds (fake)").pack(anchor="w", pady=(10, 0))
        self.refunds = ttk.Treeview(
            right,
            columns=("key", "amount", "status", "created"),
            show="headings",
            height=8,
        )
        for column, width in (
            ("key", 250),
            ("amount", 80),
            ("status", 90),
            ("created", 150),
        ):
            self.refunds.heading(column, text=column)
            self.refunds.column(column, width=width, anchor="w")
        self.refunds.pack(fill="x")

    # --- data -----------------------------------------------------------

    def _auto_refresh(self) -> None:
        self.refresh()
        self.root.after(REFRESH_MS, self._auto_refresh)

    def refresh(self) -> None:
        try:
            self._cases = {
                f"case_{case['ticket_id']}_{case['order_id']}": case
                for case in list_cases()
            }
            runs = store.list_runs(limit=500)
            by_case = {run["case_id"]: run for run in runs}

            selected_case = self.cases.selection()[0] if self.cases.selection() else None
            self.cases.delete(*self.cases.get_children())
            for case_id, case in self._cases.items():
                run = by_case.get(case_id)
                status = run["status"] if run else "not run"
                tag = {
                    PENDING: "pending",
                    "done": "done",
                    "failed": "failed",
                }.get(status, "")
                self.cases.insert(
                    "",
                    "end",
                    iid=case_id,
                    values=(
                        case["ticket_id"],
                        case["order_id"],
                        money(case["amount_cents"]),
                        case["issue"],
                        case["days_since_purchase"],
                        expected_outcome(case),
                        status,
                    ),
                    tags=(tag,) if tag else (),
                )
            if selected_case and self.cases.exists(selected_case):
                self.cases.selection_set(selected_case)

            selected_run = self.selected_run_id()
            self.runs.delete(*self.runs.get_children())
            for run in runs:
                tag = {
                    PENDING: "pending",
                    "done": "done",
                    "failed": "failed",
                }.get(run["status"], "")
                self.runs.insert(
                    "",
                    "end",
                    iid=str(run["id"]),
                    values=(
                        run["id"],
                        run["case_id"],
                        run["status"],
                        _time(run["updated_at"]),
                    ),
                    tags=(tag,) if tag else (),
                )

            if selected_run is not None and self.runs.exists(str(selected_run)):
                self.runs.selection_set(str(selected_run))
                self.on_select()
            else:
                self._show_events(None)
                self.approve_btn.configure(state="disabled")
                self.reject_btn.configure(state="disabled")

            refunds = fake_payment.list_refunds()
            self.refunds.delete(*self.refunds.get_children())
            for refund in refunds:
                self.refunds.insert(
                    "",
                    "end",
                    values=(
                        refund["key"],
                        money(refund["amount_cents"]),
                        refund["status"],
                        _time(refund["created_at"]),
                    ),
                )

            pending = store.pending_approvals()
            self.summary.configure(
                text=f"{len(runs)} runs  |  {len(pending)} pending  |  "
                f"{len(refunds)} refunds at the provider"
            )
        except Exception as exc:  # keep the window alive if the DB hiccups
            self.status.set(f"error: {exc}")

    def selected_run_id(self) -> int | None:
        selection = self.runs.selection()
        return int(selection[0]) if selection else None

    def on_case_select(self, _event=None) -> None:
        selection = self.cases.selection()
        if not selection:
            return
        case = self._cases.get(selection[0])
        if case:
            self.case_detail.set(
                f"{case['ticket_id']} - {case['subject']}: {case['body']}"
            )

    def on_select(self) -> None:
        run_id = self.selected_run_id()
        self._show_events(run_id)
        run = store.get_run(run_id) if run_id is not None else None
        enabled = (
            "normal"
            if run and run["status"] == PENDING and not self._busy
            else "disabled"
        )
        self.approve_btn.configure(state=enabled)
        self.reject_btn.configure(state=enabled)

    def _show_events(self, run_id: int | None) -> None:
        self.events.configure(state="normal")
        self.events.delete("1.0", "end")

        if run_id is None:
            self.events.insert("end", "Select a run to see its events.\n")
        else:
            run = store.get_run(run_id)
            approval = store.get_approval(run_id)
            if run:
                self.events.insert("end", f"{run['case_id']}   [{run['status']}]\n")
            if approval:
                self.events.insert(
                    "end",
                    f"approval: {approval['status']}  {money(approval['amount_cents'])}\n",
                )
            self.events.insert("end", "\n")
            for event in store.list_events(run_id):
                payload = event["payload"] or {}
                self.events.insert(
                    "end", f"{_time(event['created_at'])}  {event['type']}  {payload}\n"
                )

        self.events.configure(state="disabled")

    # --- actions --------------------------------------------------------

    def on_run_selected(self) -> None:
        selection = self.cases.selection()
        if not selection:
            self.status.set("select a case first")
            return
        ticket_id, order_id = parse_case_id(selection[0])
        self._start_worker(self._run_cases, [(ticket_id, order_id)])

    def on_run_all(self) -> None:
        pairs = [(case["ticket_id"], case["order_id"]) for case in list_cases()]
        if not messagebox.askyesno("Run all", f"Run all {len(pairs)} cases?"):
            return
        self._start_worker(self._run_cases, pairs)

    def on_reset(self) -> None:
        if not messagebox.askyesno(
            "Reset board",
            "Delete every run, approval, event, and provider refund?",
        ):
            return
        self._start_worker(self._reset_board)

    def on_sweep(self) -> None:
        self._start_worker(self._sweep)

    def on_decide(self, decision: str) -> None:
        run_id = self.selected_run_id()
        if run_id is None:
            return
        if not messagebox.askyesno("Confirm", f"{decision.title()} run {run_id}?"):
            return
        self._start_worker(self._decide, run_id, decision)

    # --- workers (never touch widgets; they only post messages) ---------

    def _start_worker(self, fn, *args) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_actions(False)
        threading.Thread(target=fn, args=args, daemon=True).start()
        self.root.after(100, self._poll_messages)

    def _poll_messages(self) -> None:
        while True:
            try:
                kind, payload = self._messages.get_nowait()
            except queue.Empty:
                break

            if kind == "status":
                self.status.set(payload)
            elif kind == "done":
                self._busy = False
                self.status.set(payload)
                self._set_actions(True)
                self.refresh()
            elif kind == "error":
                self._busy = False
                self.status.set(f"error: {payload}")
                self._set_actions(True)
                messagebox.showerror("refund-agent", str(payload))
                self.refresh()

        if self._busy:
            self.root.after(100, self._poll_messages)

    def _set_actions(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for button in (
            self.run_btn,
            self.run_all_btn,
            self.reset_btn,
            self.refresh_btn,
            self.sweep_btn,
        ):
            button.configure(state=state)

        if enabled:
            self.on_select()
        else:
            self.approve_btn.configure(state="disabled")
            self.reject_btn.configure(state="disabled")

    def _run_cases(self, pairs: list[tuple[str, str]]) -> None:
        total = len(pairs)
        errors = 0
        for index, (ticket_id, order_id) in enumerate(pairs, start=1):
            self._messages.put(
                ("status", f"running {index}/{total}: {ticket_id} {order_id} ...")
            )
            try:
                run_local(ticket_id, order_id)
            except Exception as exc:  # one bad case must not stop the rest
                errors += 1
                self._messages.put(("status", f"{ticket_id} failed: {exc}"))
        self._messages.put(("done", f"ran {total} case(s), {errors} error(s)"))

    def _decide(self, run_id: int, decision: str) -> None:
        try:
            if not store.decide_approval(run_id, decision, decided_by="gui"):
                self._messages.put(("done", f"run {run_id} has no pending approval"))
                return
            if decision == "approved":
                run = store.get_run(run_id)
                assert run is not None
                ticket_id, order_id = parse_case_id(run["case_id"])
                run_local(ticket_id, order_id)
            self._messages.put(("done", f"run {run_id} {decision}"))
        except Exception as exc:
            self._messages.put(("error", exc))

    def _sweep(self) -> None:
        try:
            resumed = sweep()
            self._messages.put(("done", f"sweep: took over {resumed} run(s)"))
        except Exception as exc:
            self._messages.put(("error", exc))

    def _reset_board(self) -> None:
        try:
            store.reset_demo()
            self._messages.put(("done", "board cleared"))
        except Exception as exc:
            self._messages.put(("error", exc))


def _time(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else ""


def main() -> None:
    root = tk.Tk()
    App(root)
    if "--smoke" in sys.argv:
        root.after(500, root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
