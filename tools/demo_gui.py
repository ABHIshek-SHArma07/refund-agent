"""A small Tkinter window over the same database. No new logic lives here.

Run it from the project folder:

    uv run --no-sync python tools/demo_gui.py

It shows runs, pending approvals, lifecycle events, and the fake provider's
refunds. Approve/Reject call the same store functions as the CLI, and approving
resumes the run through the same runner. Nothing is re-implemented.

Add --smoke to open and close it once (a quick import/layout check).
"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import messagebox, ttk

from refund_agent import fake_payment, store
from refund_agent.runner import parse_case_id, run_local
from refund_agent.steps import money
from refund_agent.sweeper import sweep

REFRESH_MS = 4000
PENDING = "pending_approval"


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title("refund-agent demo")
        root.geometry("1150x700")
        root.minsize(900, 560)

        self.status = tk.StringVar(value="ready")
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

        ttk.Button(top, text="Refresh", command=self.refresh).pack(side="right")
        ttk.Button(top, text="Sweep", command=self.on_sweep).pack(side="right", padx=6)
        self.reject_btn = ttk.Button(
            top, text="Reject", state="disabled", command=lambda: self.on_decide("rejected")
        )
        self.reject_btn.pack(side="right", padx=6)
        self.approve_btn = ttk.Button(
            top, text="Approve", state="disabled", command=lambda: self.on_decide("approved")
        )
        self.approve_btn.pack(side="right")

        body = ttk.PanedWindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=10, pady=(0, 6))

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
        for column, width, title in (
            ("id", 60, "id"),
            ("case", 230, "case"),
            ("status", 160, "status"),
            ("updated", 160, "updated"),
        ):
            self.runs.heading(column, text=title)
            self.runs.column(column, width=width, anchor="w")
        self.runs.pack(fill="both", expand=True)
        self.runs.tag_configure("pending", background="#fff3c4")
        self.runs.tag_configure("done", background="#e3f4e6")
        self.runs.tag_configure("failed", background="#fbe3e5")
        self.runs.bind("<<TreeviewSelect>>", lambda _event: self.on_select())

        ttk.Label(right, text="Selected run").pack(anchor="w")
        self.events = tk.Text(right, height=12, wrap="word", state="disabled", font=("Consolas", 9))
        self.events.pack(fill="both", expand=True)

        ttk.Label(right, text="Provider refunds (fake)").pack(anchor="w", pady=(10, 0))
        self.refunds = ttk.Treeview(
            right,
            columns=("key", "amount", "status", "created"),
            show="headings",
            height=8,
        )
        for column, width, title in (
            ("key", 250, "key"),
            ("amount", 80, "amount"),
            ("status", 90, "status"),
            ("created", 150, "created"),
        ):
            self.refunds.heading(column, text=title)
            self.refunds.column(column, width=width, anchor="w")
        self.refunds.pack(fill="x")

        ttk.Label(
            self.root,
            text="Approve = a human outranks the model. Reject = close it with no refund.",
            padding=(10, 4),
        ).pack(fill="x")
        ttk.Label(self.root, textvariable=self.status, padding=(10, 2)).pack(fill="x")

    # --- data -----------------------------------------------------------

    def _auto_refresh(self) -> None:
        self.refresh()
        self.root.after(REFRESH_MS, self._auto_refresh)

    def refresh(self) -> None:
        try:
            selected = self.selected_run_id()

            self.runs.delete(*self.runs.get_children())
            runs = store.list_runs()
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

            if selected is not None and self.runs.exists(str(selected)):
                self.runs.selection_set(str(selected))
                self.on_select()
            else:
                self._show_events(None)
                self.approve_btn.configure(state="disabled")
                self.reject_btn.configure(state="disabled")
        except Exception as exc:  # keep the window alive if the DB hiccups
            self.status.set(f"error: {exc}")

    def selected_run_id(self) -> int | None:
        selection = self.runs.selection()
        return int(selection[0]) if selection else None

    def on_select(self) -> None:
        run_id = self.selected_run_id()
        self._show_events(run_id)
        run = store.get_run(run_id) if run_id is not None else None
        enabled = "normal" if run and run["status"] == PENDING else "disabled"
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

    def on_decide(self, decision: str) -> None:
        run_id = self.selected_run_id()
        if run_id is None:
            return
        if not messagebox.askyesno("Confirm", f"{decision.title()} run {run_id}?"):
            return

        self.status.set(f"{decision} run {run_id} ...")
        self.root.update_idletasks()
        try:
            if not store.decide_approval(run_id, decision, decided_by="gui"):
                self.status.set(f"run {run_id} has no pending approval")
                return
            if decision == "approved":
                run = store.get_run(run_id)
                assert run is not None
                ticket_id, order_id = parse_case_id(run["case_id"])
                run_local(ticket_id, order_id)
            self.status.set(f"run {run_id} {decision}")
        except Exception as exc:
            self.status.set(f"error: {exc}")
            messagebox.showerror("refund-agent", str(exc))
        self.refresh()

    def on_sweep(self) -> None:
        self.status.set("sweeping ...")
        self.root.update_idletasks()
        try:
            resumed = sweep()
            self.status.set(f"sweep: took over {resumed} run(s)")
        except Exception as exc:
            self.status.set(f"error: {exc}")
            messagebox.showerror("refund-agent", str(exc))
        self.refresh()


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
