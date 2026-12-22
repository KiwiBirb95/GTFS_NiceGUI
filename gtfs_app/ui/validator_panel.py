from nicegui import run, ui

from gtfs_app.core.validator import VALIDATOR_VERSION, run_gtfs_validator_sync
from gtfs_app.guardrails import (VALIDATOR_STATS, check_capacity_for_heavy_op,
                                 get_validator_semaphore)
from gtfs_app.state import SESSIONS, AppState


def render_validator_section(state: AppState, prefix: str):
    feed = state.get_feed(prefix)

    with ui.expansion("MobilityData GTFS Validator", icon="verified").classes(
        "w-full border border-[var(--app-border)] rounded-lg"
    ):
        with ui.row().classes("w-full items-center justify-between gap-2"):
            ui.label(f"MobilityData GTFS Validator v{VALIDATOR_VERSION}").classes(
                "text-xs text-slate-500 dark:text-slate-400"
            )

            run_btn = ui.button("Run Validation", icon="play_arrow", color="primary").props("dense no-caps unelevated")

        status_row = ui.row().classes("items-center gap-2")
        with status_row:
            ui.spinner(size="sm")
            status_label = ui.label("Running MobilityData GTFS Validator in background...")
        status_row.visible = False

        @ui.refreshable
        def render_results():
            res = feed.validation_result
            if not res:
                return
            with ui.column().classes("w-full gap-2 mt-2"):
                if not res["success"]:
                    ui.label(res.get("error") or "GTFS Validator failed to run.").classes(
                        "text-red-600 dark:text-red-400 text-sm font-semibold whitespace-pre-wrap"
                    )
                    with ui.expansion("View Console Output / Logs", value=True).classes(
                        "w-full border border-[var(--app-border)] rounded-lg"
                    ):
                        ui.code(res.get("logs") or "").classes("w-full max-h-72 overflow-auto")
                    return

                notices = (res["report_json"] or {}).get("notices", [])
                errors = [n for n in notices if n.get("severity") == "ERROR"]
                warnings = [n for n in notices if n.get("severity") == "WARNING"]
                infos = [n for n in notices if n.get("severity") == "INFO"]

                with ui.row().classes("w-full gap-2 flex-wrap text-xs"):
                    ui.label(f"Total Notices: {len(notices)}").classes(
                        "app-pill tabular-nums bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20"
                    )
                    ui.label(f"Errors: {len(errors)}").classes(
                        "app-pill tabular-nums bg-red-500/10 text-red-700 dark:text-red-300 border border-red-500/20"
                    )
                    ui.label(f"Warnings: {len(warnings)}").classes(
                        "app-pill tabular-nums bg-amber-500/10 text-amber-700 dark:text-amber-300 border border-amber-500/20"
                    )
                    ui.label(f"Info: {len(infos)}").classes(
                        "app-pill tabular-nums bg-blue-500/10 text-blue-700 dark:text-blue-300 border border-blue-500/20"
                    )

                if notices:
                    seen = set()
                    rows = []
                    for n in notices:
                        key = (n.get("code"), n.get("severity"), n.get("totalNotices", 1))
                        if key not in seen:
                            seen.add(key)
                            rows.append({"Code": key[0], "Severity": key[1], "Count": key[2]})
                    with ui.expansion("Breakdown by Code", value=False).classes(
                        "w-full border border-[var(--app-border)] rounded-lg"
                    ):
                        ui.aggrid(
                            {
                                "columnDefs": [
                                    {"headerName": "Code", "field": "Code", "flex": 2},
                                    {"headerName": "Severity", "field": "Severity", "flex": 1},
                                    {"headerName": "Count", "field": "Count", "flex": 1},
                                ],
                                "rowData": rows,
                                "animateRows": False,
                            }
                        ).style("height: 260px; width: 100%;")

                if res["html_content"]:
                    report_url = f"/api/validator-report/{state.session_id}/{prefix}?t={id(res)}"
                    with ui.expansion("Interactive HTML Report", value=True).classes(
                        "w-full border border-[var(--app-border)] rounded-lg"
                    ):
                        ui.link("Open Report in New Tab", report_url, new_tab=True).classes("text-xs text-primary")
                        ui.element("iframe") \
                            .props(f'src="{report_url}"') \
                            .classes("w-full h-[720px] rounded-lg border border-[var(--app-border)] bg-white")
                else:
                    ui.label("Validation finished, but report.html was not generated.").classes(
                        "text-amber-600 dark:text-amber-400 text-sm font-semibold"
                    )

                with ui.expansion(
                    "View Console Output / Logs",
                    value=not bool(res["html_content"]),
                ).classes("w-full border border-[var(--app-border)] rounded-lg"):
                    ui.code(res.get("logs") or "").classes("w-full max-h-72 overflow-auto")

        async def on_run_click():
            state.touch()
            if not feed.tables:
                ui.notify("Load a GTFS feed first.", type="warning")
                return
            allowed, reason = check_capacity_for_heavy_op(
                SESSIONS, state.session_id, "GTFS validation"
            )
            if not allowed:
                ui.notify(reason or "Server busy.", type="warning")
                return

            run_btn.disable()
            status_row.visible = True
            sem = get_validator_semaphore()
            queued = False
            running = False
            try:
                VALIDATOR_STATS["queued"] += 1
                queued = True
                if sem.locked():
                    status_label.set_text("Waiting in validation queue (another run is active)...")
                async with sem:
                    VALIDATOR_STATS["queued"] = max(0, VALIDATOR_STATS["queued"] - 1)
                    queued = False
                    VALIDATOR_STATS["running"] += 1
                    running = True
                    status_label.set_text("Running MobilityData GTFS Validator in background...")
                    res = await run.io_bound(run_gtfs_validator_sync, feed.tables)
                    feed.validation_result = res
                    state.touch()
                    render_results.refresh()
                    ui.notify(
                        "Validation complete." if res["success"] else (res.get("error") or "Validation failed."),
                        type="positive" if res["success"] else "negative",
                    )
            finally:
                if queued:
                    VALIDATOR_STATS["queued"] = max(0, VALIDATOR_STATS["queued"] - 1)
                if running:
                    VALIDATOR_STATS["running"] = max(0, VALIDATOR_STATS["running"] - 1)
                status_label.set_text("Running MobilityData GTFS Validator in background...")
                status_row.visible = False
                run_btn.enable()

        run_btn.on_click(on_run_click)
        render_results()
