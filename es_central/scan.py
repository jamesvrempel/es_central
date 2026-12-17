"""Keeps the ES Central App and ES Central Site records in step with the bench."""

import os

import frappe
from frappe.utils import get_bench_path, now_datetime

from es_central import bench_ops
from es_central.bench_ops import OpsError

SETTINGS = "ES Central Settings"
APP = "ES Central App"
SITE = "ES Central Site"
LOG = "ES Central Update Log"

SCAN_KEY = "es_central_scan_running"
SCOPE_ALL = "All apps on the bench"


def bench_path():
	return os.path.abspath(get_bench_path())


def get_settings():
	return frappe.get_single(SETTINGS)


def get_login(settings):
	"""The login for the remotes, as bench_ops.auth_env takes it."""
	return {
		"token": settings.get_password("github_token", raise_exception=False) or "",
		"username": settings.git_username or "",
		"password": settings.get_password("git_password", raise_exception=False) or "",
		"host": settings.git_host or "",
	}


def is_managed(settings, info):
	"""Whether ES Central may update this app."""
	if not info.get("is_git"):
		return False
	if (settings.manage_scope or "") == SCOPE_ALL:
		return True
	owner = (settings.github_owner or "").strip().lower()
	return bool(owner) and info.get("host") == "github.com" and (info.get("owner") or "").lower() == owner


def app_status(doc):
	if not doc.is_git:
		return "No Git"
	if not doc.managed:
		return "Not Managed"
	if not doc.branch:
		return "Pinned"
	if doc.check_error:
		return "Check Failed"
	if not doc.remote_commit:
		return "Not Checked"
	return "Up to Date" if doc.remote_commit == doc.current_commit else "Update Available"


def sync_apps(check_remote=False, only=None):
	"""Read every app on the bench into its ES Central App record.

	check_remote also asks each managed app's remote for its newest commit.
	"""
	settings = get_settings()
	bench = bench_path()
	env = bench_ops.command_env(bench, settings.extra_path)
	token = get_login(settings) if check_remote else ""
	on_bench = bench_ops.list_bench_apps(bench)

	for app in on_bench:
		if only and app not in only:
			continue
		info = bench_ops.app_info(bench, app, env=env)
		doc = frappe.get_doc(APP, app) if frappe.db.exists(APP, app) else frappe.new_doc(APP)
		doc.app_name = app
		doc.app_title = info["title"] or app
		doc.installed_version = info["version"]
		doc.is_git = 1 if info["is_git"] else 0
		doc.managed = 1 if is_managed(settings, info) else 0
		doc.branch = info["branch"]
		moved = bool(doc.current_commit) and doc.current_commit != info["commit"]
		doc.current_commit = info["commit"]
		doc.commit_date = info["commit_date"]
		doc.commit_message = info["commit_message"]
		doc.repository = bench_ops.browse_url(info["remote_url"]) or info["repository"]
		doc.github_owner = info["owner"]
		doc.shallow = 1 if info["shallow"] else 0
		doc.local_changes = 1 if info["local_changes"] else 0
		if not doc.update_mode:
			doc.update_mode = "Manual"

		if check_remote and doc.managed and doc.branch:
			try:
				doc.remote_commit = bench_ops.remote_head(bench, info, token=token, env=env)
				doc.check_error = ""
			except OpsError as exc:
				doc.check_error = str(exc)
			except Exception as exc:
				doc.check_error = f"Could not check: {exc}"
			doc.last_checked = now_datetime()
		elif not doc.managed or not doc.branch:
			doc.remote_commit = ""
			doc.check_error = ""
		elif moved and doc.remote_commit != doc.current_commit:
			# The app was moved to another commit outside a check (a pull or checkout by
			# hand), so the last answer from the remote says nothing about this commit.
			# Show it as not checked instead of offering an update that may not exist.
			doc.remote_commit = ""
			doc.check_error = ""

		doc.status = app_status(doc)
		doc.flags.ignore_permissions = True
		doc.save()

	if not only:
		for name in frappe.get_all(APP, pluck="name"):
			if name not in on_bench:
				frappe.delete_doc(APP, name, ignore_permissions=True, force=True)
	frappe.db.commit()


def sync_sites():
	"""Read every site folder and the apps installed on each site."""
	settings = get_settings()
	bench = bench_path()
	env = bench_ops.command_env(bench, settings.extra_path)
	sites = bench_ops.list_sites(bench)
	uses = {}

	for site in sites:
		apps, error = bench_ops.site_apps(bench, site, env=env)
		doc = frappe.get_doc(SITE, site) if frappe.db.exists(SITE, site) else frappe.new_doc(SITE)
		doc.site_name = site
		doc.is_current = 1 if site == frappe.local.site else 0
		doc.last_scanned = now_datetime()
		doc.scan_error = error
		if not error:
			doc.apps = "\n".join(apps)
			doc.app_count = len(apps)
			for app in apps:
				uses.setdefault(app, []).append(site)
		else:
			# Keep the last known list, so a site that is briefly down does not look empty.
			for app in (doc.apps or "").split():
				uses.setdefault(app, []).append(site)
		doc.flags.ignore_permissions = True
		doc.save()

	for name in frappe.get_all(SITE, pluck="name"):
		if name not in sites:
			frappe.delete_doc(SITE, name, ignore_permissions=True, force=True)

	for name in frappe.get_all(APP, pluck="name"):
		listed = uses.get(name, [])
		frappe.db.set_value(
			APP, name, {"sites": "\n".join(listed), "site_count": len(listed)}, update_modified=False
		)
	frappe.db.commit()


def scan_running():
	return bool(frappe.cache().get_value(SCAN_KEY))


def full_scan(check_remote=True):
	"""Apps, sites and (optionally) what is new on the remotes. Runs as a background job."""
	frappe.cache().set_value(SCAN_KEY, 1, expires_in_sec=900)
	try:
		sync_apps(check_remote=check_remote)
		sync_sites()
	finally:
		frappe.cache().delete_value(SCAN_KEY)


def hourly_check():
	"""Scheduler entry point."""
	from es_central import runner

	settings = get_settings()
	if not settings.check_enabled or runner.update_running():
		return
	full_scan(check_remote=True)
