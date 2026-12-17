"""What the console page and the form buttons call. System Managers only."""

import json
import os

import frappe
from frappe import _

from es_central import bench_ops, runner, scan

SCAN_JOB = "es_central_scan"

APP_FIELDS = [
	"name",
	"app_title",
	"installed_version",
	"status",
	"managed",
	"is_git",
	"update_mode",
	"branch",
	"current_commit",
	"remote_commit",
	"commit_date",
	"commit_message",
	"repository",
	"local_changes",
	"sites",
	"site_count",
	"last_checked",
	"last_updated",
	"check_error",
]
SITE_FIELDS = ["name", "is_current", "app_count", "apps", "last_scanned", "scan_error"]
LOG_FIELDS = ["name", "status", "trigger", "started", "finished", "duration", "apps_requested", "apps_updated", "current_step"]


def has_app_permission():
	return "System Manager" in frappe.get_roles()


@frappe.whitelist()
def get_console():
	"""Everything the console shows, in one call."""
	frappe.only_for("System Manager")
	runner.close_stale_runs()
	settings = scan.get_settings()
	bench = scan.bench_path()

	on_bench = bench_ops.list_bench_apps(bench)
	order = {app: index for index, app in enumerate(on_bench)}
	apps = frappe.get_all(scan.APP, fields=APP_FIELDS, limit_page_length=0)
	apps.sort(key=lambda row: (0 if row.managed else 1, order.get(row.name, 999)))

	active = frappe.get_all(
		scan.LOG, filters={"status": ("in", ["Queued", "Running"])}, fields=LOG_FIELDS, order_by="creation desc", limit=1
	)
	return {
		"bench_path": bench,
		"site": frappe.local.site,
		"scanned": bool(apps),
		"scan_running": scan.scan_running(),
		"apps": apps,
		"sites": frappe.get_all(scan.SITE, fields=SITE_FIELDS, order_by="name asc", limit_page_length=0),
		"active_run": active[0] if active else None,
		"recent_runs": frappe.get_all(scan.LOG, fields=LOG_FIELDS, order_by="creation desc", limit=5),
		"settings": {
			"github_owner": settings.github_owner,
			"manage_scope": settings.manage_scope,
			"has_token": bench_ops.has_login(scan.get_login(settings)),
			"git_username": settings.git_username or "",
			"git_host": settings.git_host or "github.com",
			"has_password": bool(settings.get_password("git_password", raise_exception=False)),
			"auto_update": settings.auto_update,
			"frequency": settings.frequency,
			"update_time": str(settings.update_time or ""),
			"weekday": settings.weekday,
			"controller_site": settings.controller_site,
			"bench_command": bench_ops.find_bench_command(bench, settings.bench_command),
			"restart_after_update": settings.restart_after_update,
			"restart_command": settings.restart_command,
		},
	}


@frappe.whitelist()
def rescan(check_remote=1):
	"""Read the bench again, in the background. The page asks get_console until it is done."""
	frappe.only_for("System Manager")
	if scan.scan_running():
		return {"queued": False, "running": True}
	frappe.cache().set_value(scan.SCAN_KEY, 1, expires_in_sec=900)
	frappe.enqueue(
		"es_central.scan.full_scan",
		queue="long",
		timeout=900,
		job_id=SCAN_JOB,
		deduplicate=True,
		check_remote=bool(frappe.utils.cint(check_remote)),
	)
	return {"queued": True}


@frappe.whitelist()
def set_update_mode(app, mode):
	frappe.only_for("System Manager")
	if mode not in ("Manual", "Automatic"):
		frappe.throw(_("Update mode must be Manual or Automatic."))
	doc = frappe.get_doc(scan.APP, app)
	if mode == "Automatic" and not doc.managed:
		frappe.throw(_("{0} is not managed by ES Central.").format(app))
	doc.update_mode = mode
	doc.save()
	return {"app": doc.name, "update_mode": doc.update_mode}


@frappe.whitelist(methods=["POST"])
def save_login(username=None, password=None, host=None):
	"""Store the username and password for the repositories, from the console's login prompt.

	The password goes into the encrypted Password field of ES Central Settings.
	An empty password keeps the one already stored.
	"""
	frappe.only_for("System Manager")
	settings = scan.get_settings()
	username = (username or "").strip()
	if not username:
		frappe.throw(_("Enter a username."))
	has_stored = bool(settings.get_password("git_password", raise_exception=False))
	if not password and not has_stored:
		frappe.throw(_("Enter a password or token."))
	settings.git_username = username
	settings.git_host = (host or "").strip() or "github.com"
	if password:
		settings.git_password = password
	settings.save()
	rescan()
	return {"saved": True, "host": settings.git_host}


@frappe.whitelist(methods=["POST"])
def clear_login():
	"""Remove the stored username and password. The GitHub token, if any, is left alone."""
	frappe.only_for("System Manager")
	settings = scan.get_settings()
	settings.git_username = ""
	settings.git_password = ""
	settings.save()
	return {"cleared": True}


@frappe.whitelist()
def update_apps(apps):
	"""Start an update of the named apps. Returns the name of its log."""
	frappe.only_for("System Manager")
	if isinstance(apps, str):
		try:
			apps = json.loads(apps)
		except ValueError:
			apps = [apps]
	if not isinstance(apps, list) or not all(isinstance(app, str) for app in apps):
		frappe.throw(_("Pass a list of app names."))
	return {"log": runner.start_update(apps, "Manual")}


@frappe.whitelist()
def get_run(name):
	"""Status and output of one run, for the page to follow while it is going."""
	frappe.only_for("System Manager")
	runner.close_stale_runs()
	log = frappe.get_doc(scan.LOG, name)
	output = log.output or ""
	if log.status in ("Queued", "Running") and log.log_file:
		# Only ever read a file from ES Central's own log folder.
		folder = os.path.realpath(runner.log_dir(scan.bench_path()))
		if os.path.dirname(os.path.realpath(log.log_file)) == folder:
			output = runner.read_tail(log.log_file, 60_000)
	return {
		"name": log.name,
		"status": log.status,
		"current_step": log.current_step,
		"summary": log.summary,
		"error": log.error,
		"suggested_fix": log.suggested_fix,
		"output": output[-60_000:],
	}
