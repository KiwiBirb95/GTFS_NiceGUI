import contextlib
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from nicegui import run, ui

from gtfs_core import create_gtfs_zip_bytes
from guardrails import (JAVA_XMX, VALIDATOR_STATS, check_capacity_for_heavy_op,
                        get_validator_semaphore)
from state import SESSIONS, AppState, get_app_dir, get_bundle_dir, resource_path

VALIDATOR_VERSION = "8.0.1"
VALIDATOR_URL = (
    f"https://github.com/MobilityData/gtfs-validator/releases/download/"
    f"v{VALIDATOR_VERSION}/gtfs-validator-{VALIDATOR_VERSION}-cli.jar"
)
MIN_JAVA_MAJOR = 17
# Operator setting only: the server executes this file, so it must never come from the page.
VALIDATOR_JAR = os.environ.get("GTFS_VALIDATOR_JAR", "").strip()


def _parse_java_major(version_output: str) -> tuple[int | None, str | None]:
    match = re.search(r'version\s+"([^"]+)"', version_output or "")
    if not match:
        return None, None
    raw = match.group(1)
    nums = [int(p) for p in re.findall(r"\d+", raw.split("-")[0])]
    if not nums:
        return None, raw
    if nums[0] == 1 and len(nums) > 1:
        return nums[1], raw
    return nums[0], raw


def find_java_executable(min_major: int = MIN_JAVA_MAJOR) -> tuple[str | None, str | None, str | None]:
    """Locate a Java executable meeting `min_major`, preferring bundled JREs and the active env."""
    exe_name = "java.exe" if os.name == "nt" else "java"
    prefix_path = Path(sys.prefix)
    candidates: list[str] = [
        str(get_app_dir() / "jre" / "bin" / exe_name),
        str(get_bundle_dir() / "jre" / "bin" / exe_name),
        str(prefix_path / "Library" / "bin" / "java.exe"),
        str(prefix_path / "Library" / "lib" / "jvm" / "bin" / "java.exe"),
        str(prefix_path / "bin" / "java"),
    ]

    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(str(Path(java_home) / "bin" / exe_name))

    which_java = shutil.which("java")
    if which_java:
        candidates.append(which_java)

    if os.name == "nt":
        for pattern in (
            r"C:\Program Files\Java\*\bin\java.exe",
            r"C:\Program Files\Eclipse Adoptium\*\bin\java.exe",
            r"C:\Program Files\Microsoft\jdk*\bin\java.exe",
            r"C:\Program Files\Zulu\*\bin\java.exe",
            r"C:\Program Files\Amazon Corretto\*\bin\java.exe",
            r"C:\Program Files\BellSoft\*\bin\java.exe",
        ):
            candidates.extend(sorted(glob.glob(pattern), reverse=True))

    seen: set[str] = set()
    unique_candidates: list[str] = []
    for cand in candidates:
        if not cand:
            continue
        p = Path(cand)
        if not p.is_file():
            continue
        try:
            key = str(p.resolve())
        except OSError:
            key = os.path.abspath(str(p))
        if os.name == "nt":
            key = os.path.normcase(key)
        if key not in seen:
            seen.add(key)
            unique_candidates.append(str(p))

    found_older: list[str] = []
    for cand in unique_candidates:
        try:
            proc = subprocess.run(
                [cand, "-version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except Exception as e:
            found_older.append(f"{cand} (failed to run: {e})")
            continue

        ver_out = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
        major, raw_ver = _parse_java_major(ver_out)
        if major is not None and major >= min_major:
            return cand, raw_ver, None
        found_older.append(f"{cand} (version {raw_ver or 'unknown'})")

    found_detail = (
        f" Found Java installation(s): {', '.join(found_older)}."
        if found_older
        else " No Java executable was found."
    )
    error_msg = (
        f"MobilityData GTFS Validator {VALIDATOR_VERSION} requires Java {min_major}+.{found_detail} "
        f"Install OpenJDK {min_major} in your active environment (e.g. `conda install -n gtfs-env -y openjdk={min_major}`)."
    )
    return None, None, error_msg


def _pick_writable_jar_target(default_name: str) -> Path:
    app_dir = get_app_dir()
    if os.access(app_dir, os.W_OK):
        return app_dir / default_name
    fallback_dir = Path.home() / ".gtfs-studio"
    fallback_dir.mkdir(parents=True, exist_ok=True)
    return fallback_dir / default_name


def ensure_validator_jar(jar_path: str | None = None):
    default_name = f"gtfs-validator-{VALIDATOR_VERSION}-cli.jar"
    requested = (jar_path or "").strip()

    if not requested or requested == default_name:
        for cand in (
            resource_path(default_name),
            Path(default_name),
            Path.home() / ".gtfs-studio" / default_name,
        ):
            if cand.is_file() and cand.stat().st_size > 0:
                return str(cand.resolve()), None
        p = _pick_writable_jar_target(default_name)
    else:
        p = Path(requested)
        if not p.is_file() and not p.is_absolute():
            bundled = resource_path(requested)
            if bundled.is_file() and bundled.stat().st_size > 0:
                return str(bundled.resolve()), None

    if not p.is_file() or p.stat().st_size == 0:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(VALIDATOR_URL, str(p))
        except Exception as e:
            return None, f"Failed to download validator JAR from {VALIDATOR_URL}: {e}"
    return str(p.resolve()), None


def run_gtfs_validator_sync(jar_path: str | None, tables_dict: dict) -> dict:
    resolved_jar, err = ensure_validator_jar(jar_path)
    if err:
        return {"success": False, "error": err, "report_json": None, "html_content": None, "logs": err}

    java_bin, java_ver, java_err = find_java_executable()
    if java_err:
        return {"success": False, "error": java_err, "report_json": None, "html_content": None, "logs": java_err}

    with tempfile.TemporaryDirectory() as tmpdir:
        input_zip = os.path.join(tmpdir, "gtfs_feed.zip")
        output_dir = os.path.join(tmpdir, "output")
        os.makedirs(output_dir, exist_ok=True)

        with open(input_zip, "wb") as f:
            f.write(create_gtfs_zip_bytes(tables_dict))

        cmd = [java_bin, f"-Xmx{JAVA_XMX}", "-jar", resolved_jar, "-i", input_zip, "-o", output_dir]
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except Exception as e:
            err_msg = f"Error executing Java CLI: {e}"
            return {
                "success": False,
                "error": err_msg,
                "report_json": None,
                "html_content": None,
                "logs": err_msg,
            }

        report_json = None
        html_content = None
        json_path = os.path.join(output_dir, "report.json")
        html_path = os.path.join(output_dir, "report.html")

        if os.path.exists(json_path):
            with open(json_path, "r", encoding="utf-8", errors="replace") as f:
                with contextlib.suppress(json.JSONDecodeError, OSError):
                    report_json = json.load(f)
        if os.path.exists(html_path):
            with open(html_path, "r", encoding="utf-8", errors="replace") as f:
                html_content = f.read()

        ok = (result.returncode == 0) and (report_json is not None or html_content is not None)
        error_msg = None
        if not ok:
            if result.returncode != 0:
                error_msg = (
                    f"GTFS Validator exited with code {result.returncode}. "
                    "See Console Output / Logs below for details."
                )
            else:
                error_msg = (
                    "GTFS Validator completed but did not generate report.json or report.html. "
                    "See Console Output / Logs below for details."
                )

        cmd_str = " ".join(cmd)
        logs = (
            f"=== JAVA ===\n{java_bin} (version {java_ver or 'unknown'})\n\n"
            f"=== COMMAND ===\n{cmd_str}\n\n"
            f"=== EXIT CODE ===\n{result.returncode}\n\n"
            f"=== STDOUT ===\n{result.stdout}\n\n"
            f"=== STDERR ===\n{result.stderr}"
        )
        return {
            "success": ok,
            "error": error_msg,
            "report_json": report_json,
            "html_content": html_content,
            "logs": logs,
        }


def render_validator_section(state: AppState, prefix: str):
    feed = state.get_feed(prefix)

    with ui.expansion("MobilityData GTFS Validator", icon="verified").classes(
        "w-full border border-[var(--app-border)] rounded-lg"
    ):
        with ui.row().classes("w-full items-center gap-2"):
            ui.label(f"Version {VALIDATOR_VERSION}").classes("flex-1 text-sm text-slate-500 dark:text-slate-400")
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
                    res = await run.io_bound(run_gtfs_validator_sync, VALIDATOR_JAR, feed.tables)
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