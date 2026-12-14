"""`samta-tracker timesheets list | view | today`."""

import json
from datetime import date
from enum import Enum
from typing import Any, Dict, List, Optional

import typer

from src.cli.commands._common import (
    ALL_OPTION, LIMIT_OPTION, PAGE_OPTION, day_total_hours, load_timesheet_for_day, logs_on_day,
    fetch_timesheet, require_yes_or_terminal, run_list,
)
from src.cli.context import get_context
from src.cli.errors import ERROR, USAGE, CliError, handle_errors
from src.cli.output import GlobalOptions, emit_data, render_details, success
from src.core import dates

timesheets_app = typer.Typer(help="List and inspect timesheets.", no_args_is_help=True)


class Status(str, Enum):
    draft = "draft"
    submitted = "submitted"
    billed = "billed"
    payslip = "payslip"
    completed = "completed"
    cancelled = "cancelled"


_DATE_HELP = dates.HELP
_LOG_COLUMNS = [
    ("idx", "#"), ("activity_type", "ACTIVITY"), ("project_name", "PROJECT"), ("from_time", "FROM"),
    ("to_time", "TO"), ("hours", "HOURS"), ("is_billable", "BILLABLE"), ("description", "DESCRIPTION"),
]
NO_LOGS_OPTION = typer.Option(False, "--no-logs", help="Hide the time-log rows.")


def _parse_date_option(value: Optional[str], flag: str) -> Optional[date]:
    if value is None:
        return None
    try:
        return dates.parse_date(value)
    except ValueError as exc:
        raise CliError(f"{flag}: {exc}", USAGE)


def _log_rows(logs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Tidy time-log rows for display (minutes precision, yes/no billable)."""
    rows = []
    for log in logs:
        row = dict(log)
        row["project_name"] = log.get("project_name") or log.get("project")
        for key in ("from_time", "to_time"):
            row[key] = str(log.get(key) or "")[:16] or None
        hours = log.get("hours")
        row["hours"] = round(float(hours), 2) if hours not in (None, "") else None
        row["is_billable"] = bool(log.get("is_billable"))
        rows.append(row)
    return rows


def _print_timesheet(detail: Dict[str, Any], opts: GlobalOptions, logs: Optional[List[Dict[str, Any]]], extra=()) -> None:
    amount = detail.get("total_billable_amount")
    currency = detail.get("currency") or ""
    print(render_details(
        [
            ("Timesheet", detail.get("name")), ("Status", detail.get("status")),
            ("Workflow", detail.get("workflow_state")), ("Employee", detail.get("employee_name")),
            ("Department", detail.get("department")), ("Company", detail.get("company")),
            ("Period", f"{detail.get('start_date') or '-'} → {detail.get('end_date') or '-'}"),
            ("Total hours", detail.get("total_hours")), ("Billable hours", detail.get("total_billable_hours")),
            ("Billable amount", f"{amount} {currency}".strip() if amount not in (None, "") else None),
            *extra,
        ],
        opts.color,
    ))
    if logs is not None:
        print()
        if logs:
            emit_data(_log_rows(logs), _LOG_COLUMNS, opts)
        else:
            print("No time logs.")


@timesheets_app.command("list")
@handle_errors
def list_(
    ctx: typer.Context,
    status: Optional[Status] = typer.Option(None, "--status", help="Only timesheets with this status."),
    workflow_state: Optional[str] = typer.Option(None, "--workflow-state", help="Exact workflow state, e.g. Approved."),
    from_: Optional[str] = typer.Option(None, "--from", help=f"Starting on or after this date ({_DATE_HELP})."),
    to: Optional[str] = typer.Option(None, "--to", help=f"Ending on or before this date ({_DATE_HELP})."),
    employee: Optional[str] = typer.Option(None, "--employee", help="Employee id (default: you). See `samta-tracker employees`."),
    all_employees: bool = typer.Option(False, "--all-employees", help="Everyone's timesheets that you have permission to see."),
    limit: Optional[int] = LIMIT_OPTION,
    page: int = PAGE_OPTION,
    all_pages: bool = ALL_OPTION,
) -> None:
    """List your timesheets (or other people's you may see), newest first."""
    if all_employees and employee:
        raise CliError("--all-employees cannot be combined with --employee.", USAGE)
    from_date = _parse_date_option(from_, "--from")
    to_date = _parse_date_option(to, "--to")
    if from_date and to_date and from_date > to_date:
        raise CliError("--from is after --to.", USAGE)
    service = get_context(ctx).timesheets

    def fetch(start: int, count: int):
        return service.get_timesheets(
            start=start, page_length=count, employee=employee,
            status=status.value.capitalize() if status else None,
            workflow_state=workflow_state, from_date=from_date, to_date=to_date,
            all_employees=all_employees,
        )

    columns = [("name", "NAME"), ("status", "STATUS"), ("workflow_state", "WORKFLOW"), ("start_date", "START"),
               ("end_date", "END"), ("total_hours", "HOURS")]
    if all_employees or employee:  # whose timesheet it is only matters when it may not be yours
        columns.insert(1, ("employee_name", "EMPLOYEE"))
    run_list(
        ctx, fetch, columns,
        noun="timesheets", quiet_key="name", limit=limit, page=page, all_pages=all_pages,
    )


@timesheets_app.command("view")
@handle_errors
def view(
    ctx: typer.Context,
    name: str = typer.Argument(..., metavar="NAME", help="Timesheet name, e.g. TS-2026-00418."),
    no_logs: bool = NO_LOGS_OPTION,
) -> None:
    """Show one timesheet with its time logs."""
    opts: GlobalOptions = ctx.obj
    detail = fetch_timesheet(get_context(ctx).timesheets, name)
    if opts.json_mode:
        print(json.dumps(detail, indent=2, ensure_ascii=False, default=str))
        return
    _print_timesheet(detail, opts, None if no_logs else detail.get("time_logs") or [])


@timesheets_app.command("today")
@handle_errors
def today(
    ctx: typer.Context,
    on: Optional[str] = typer.Option(None, "--date", help=f"Another day instead of today ({_DATE_HELP})."),
    no_logs: bool = NO_LOGS_OPTION,
) -> None:
    """Show the timesheet covering today, with that day's time logs."""
    opts: GlobalOptions = ctx.obj
    day = _parse_date_option(on, "--date") or date.today()
    iso = day.isoformat()
    service = get_context(ctx).timesheets

    detail = load_timesheet_for_day(service, iso)
    day_logs = logs_on_day(detail, iso)
    hours = round(day_total_hours(detail, iso), 4)

    if opts.json_mode:
        print(json.dumps({"date": iso, "hours_on_date": hours, "timesheet": detail},
                         indent=2, ensure_ascii=False, default=str))
        return
    _print_timesheet(detail, opts, None if no_logs else day_logs, extra=[(f"Logged on {iso}", f"{hours} h")])


# ── submit and delete ─────────────────────────────────────────────────────
def _confirm_in_terminal(ask: bool, preview: str, question: str) -> None:
    import sys

    if ask:
        print(preview, file=sys.stderr)
        if not typer.confirm(question, default=False):
            raise CliError("Nothing changed.", ERROR)


def _timesheet_summary(detail: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": detail.get("name"), "status": detail.get("status"), "workflow_state": detail.get("workflow_state"),
        "period": f"{detail.get('start_date')} -> {detail.get('end_date')}",
        "entries": len(detail.get("time_logs") or []), "total_hours": detail.get("total_hours"),
        "billable_hours": detail.get("total_billable_hours"),
    }


@timesheets_app.command("submit")
@handle_errors
def submit(
    ctx: typer.Context,
    name: str = typer.Argument(..., metavar="NAME", help="Timesheet name, e.g. TS-2026-00418."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Check that it can be submitted, without submitting."),
) -> None:
    """Submit a Pending timesheet for approval (you cannot undo this yourself)."""
    opts: GlobalOptions = ctx.obj
    service = get_context(ctx).timesheets
    detail = fetch_timesheet(service, name)
    actions = service.get_workflow_actions(name.strip())
    summary = {**_timesheet_summary(detail), "available_actions": actions}
    preview = render_details(
        [("Timesheet", detail.get("name")), ("Workflow", detail.get("workflow_state")),
         ("Period", f"{detail.get('start_date')} → {detail.get('end_date')}"),
         ("Entries", len(detail.get("time_logs") or [])), ("Total hours", detail.get("total_hours")),
         ("Action", "Submit" if "Submit" in actions else f"not available ({', '.join(actions) or 'none'})")],
        opts.color,
    )

    if dry_run:
        if opts.json_mode:
            print(json.dumps({"dry_run": True, **summary}, indent=2, ensure_ascii=False))
        else:
            print(preview)
            success("Dry run: nothing was submitted.", opts)
        return

    ask = require_yes_or_terminal(opts, "Submitting a timesheet")
    _confirm_in_terminal(ask, preview, "Submit it for approval? You cannot undo this yourself.")
    result = service.submit_timesheet(name.strip())
    if opts.json_mode:
        print(json.dumps({"submitted": True, **_timesheet_summary(result)}, indent=2, ensure_ascii=False))
    else:
        success(f"Submitted {result.get('name')} · now {result.get('workflow_state')}.", opts)


def _run_workflow_action(ctx: typer.Context, name: str, action: str, dry_run: bool, verb: str) -> None:
    opts: GlobalOptions = ctx.obj
    service = get_context(ctx).timesheets
    detail = fetch_timesheet(service, name)
    actions = service.get_workflow_actions(name.strip())
    ok = action.lower() in [a.lower() for a in actions]
    summary = {**_timesheet_summary(detail), "available_actions": actions}
    preview = render_details(
        [("Timesheet", detail.get("name")), ("Employee", detail.get("employee_name")),
         ("Workflow", detail.get("workflow_state")),
         ("Period", f"{detail.get('start_date')} → {detail.get('end_date')}"),
         ("Total hours", detail.get("total_hours")),
         ("Action", action if ok else f"{action} not available ({', '.join(actions) or 'none'})")],
        opts.color,
    )
    if dry_run:
        if opts.json_mode:
            print(json.dumps({"dry_run": True, **summary}, indent=2, ensure_ascii=False))
        else:
            print(preview)
            success(f"Dry run: nothing was {verb}.", opts)
        return
    ask = require_yes_or_terminal(opts, f"Applying '{action}' to a timesheet")
    _confirm_in_terminal(ask, preview, f"Apply '{action}'? You cannot undo this yourself.")
    result = service.apply_workflow_action(name.strip(), action)
    if opts.json_mode:
        print(json.dumps({"applied": action, **_timesheet_summary(result)}, indent=2, ensure_ascii=False))
    else:
        success(f"{action}: {result.get('name')} · now {result.get('workflow_state')}.", opts)


@timesheets_app.command("approve")
@handle_errors
def approve(
    ctx: typer.Context,
    name: str = typer.Argument(..., metavar="NAME", help="Timesheet name, e.g. TS-2026-00418."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Check that it can be approved, without approving."),
) -> None:
    """Approve a submitted timesheet (needs the approver role on the server)."""
    _run_workflow_action(ctx, name, "Approve", dry_run, "approved")


@timesheets_app.command("action")
@handle_errors
def action(
    ctx: typer.Context,
    name: str = typer.Argument(..., metavar="NAME", help="Timesheet name."),
    workflow_action: str = typer.Argument(..., metavar="ACTION", help="Workflow action, e.g. Submit, Approve, Reject."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show whether the action is available, without applying it."),
) -> None:
    """Apply any workflow action the server allows you, on any timesheet you can see."""
    _run_workflow_action(ctx, name, workflow_action, dry_run, "changed")


@timesheets_app.command("rm")
@handle_errors
def rm(
    ctx: typer.Context,
    name: str = typer.Argument(..., metavar="NAME", help="Timesheet name, e.g. TS-2026-00418."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be deleted without deleting it."),
) -> None:
    """Delete a whole Pending timesheet and all of its entries."""
    opts: GlobalOptions = ctx.obj
    service = get_context(ctx).timesheets
    detail = fetch_timesheet(service, name)
    summary = _timesheet_summary(detail)
    preview = render_details(
        [("Timesheet", detail.get("name")), ("Workflow", detail.get("workflow_state")),
         ("Period", f"{detail.get('start_date')} → {detail.get('end_date')}"),
         ("Entries", len(detail.get("time_logs") or [])), ("Total hours", detail.get("total_hours"))],
        opts.color,
    )

    if dry_run:
        if opts.json_mode:
            print(json.dumps({"dry_run": True, **summary}, indent=2, ensure_ascii=False))
        else:
            print(preview)
            success("Dry run: nothing was deleted.", opts)
        return

    ask = require_yes_or_terminal(opts, "Deleting a timesheet")
    _confirm_in_terminal(ask, preview, f"Delete {detail.get('name')} and its {summary['entries']} entries?")
    service.delete_timesheet(name.strip())
    if opts.json_mode:
        print(json.dumps({"deleted": True, **summary}, indent=2, ensure_ascii=False))
    else:
        success(f"Deleted {detail.get('name')}.", opts)
