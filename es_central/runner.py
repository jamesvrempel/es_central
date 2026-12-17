"""Starts an update and keeps its record.

An update ends by restarting the bench, which stops every web worker and
background worker. So the update does not run inside one of them: it runs as
its own process, started here and left to finish by itself.

    env/bin/python -m es_central.runner <site> <log name>     (from sites/)
"""

import contextlib
import fcntl
import json
import os
import subprocess
import sys
import time
import traceback

from es_central import bench_ops, suggestions, updater

SETTINGS = "ES Central Settings"
APP = "ES Central App"
LOG = "ES Central Update Log"

RESTART_STEP = "Restarting the bench"
# A run that never got going (the process did not start) is closed after this long.
QUEUED_GRACE_MINUTES = 5
OUTPUT_LIMIT = 200_000


# ---------------------------------------------------------------- shared by both sides


def log_dir(bench):
	path = os.path.join(bench, "logs", "es_central")
	os.makedirs(path, exist_ok=True)
	return path


def lock_file(bench):
	return os.path.join(log_dir(bench), "update.lock")


def try_lock(bench):
	"""Take the bench-wide update lock. Returns the open file, or None when a run holds it.

	The lock belongs to the process, so it is released when the run ends for
	any reason, including being killed.
	"""
	handle = open(lock_file(bench), "a+")
	try:
		fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
	except OSError:
		handle.close()
		return None
	return handle


def read_tail(path, limit=OUTPUT_LIMIT):
	try:
		with open(path, "rb") as handle:
			handle.seek(0, os.SEEK_END)
			size = handle.tell()
			handle.seek(max(0, size - limit))
			return handle.read().decode("utf-8", errors="replace")
	except OSError:
		return ""


# ---------------------------------------------------------------- site side (imports frappe)


def update_running(bench=None):
	from es_central import scan

	handle = try_lock(bench or scan.bench_path())
	if handle is None:
		return True
	handle.close()
	return False


def close_stale_runs():
	"""Close records whose process is gone."""
	import frappe
	from frappe.utils import add_to_date, now_datetime

	if update_running():
		return
	cutoff = add_to_date(now_datetime(), minutes=-QUEUED_GRACE_MINUTES)
	for row in frappe.get_all(
		LOG,
		filters={"status": ("in", ["Queued", "Running"])},
		fields=["name", "status", "current_step", "pending_status", "started", "log_file"],
	):
		if row.status == "Queued" and row.started and row.started > cutoff:
			continue
		values = {"finished": now_datetime(), "output": read_tail(row.log_file) if row.log_file else ""}
		if row.current_step == RESTART_STEP and row.pending_status:
			# The restart stopped the update process itself. Everything before it was stored.
			values["status"] = row.pending_status
			values["current_step"] = "Done (the restart also ended the update process)"
		else:
			values["status"] = "Failed"
			values["error"] = "The update process stopped before it reported a result. See the output."
		frappe.db.set_value(LOG, row.name, values)
	frappe.db.commit()


def start_update(apps, trigger="Manual"):
	"""Record a run and start its process. Returns the log name."""
	import frappe
	from frappe import _
	from frappe.utils import now_datetime

	from es_central import scan

	bench = scan.bench_path()
	on_bench = bench_ops.list_bench_apps(bench)
	managed = set(frappe.get_all(APP, filters={"managed": 1}, pluck="name"))
	wanted = [app for app in on_bench if app in set(apps)]
	not_allowed = [app for app in apps if app not in managed or app not in on_bench]
	if not_allowed:
		frappe.throw(_("Not managed by ES Central: {0}").format(", ".join(not_allowed)))
	if not wanted:
		frappe.throw(_("Choose at least one app."))

	close_stale_runs()
	if update_running(bench):
		frappe.throw(_("An update is already running on this bench. Follow it in the update log."))

	log = frappe.new_doc(LOG)
	log.status = "Queued"
	log.trigger = trigger
	log.apps_requested = "\n".join(wanted)
	log.started = now_datetime()
	log.started_by = frappe.session.user
	log.current_step = "Starting"
	log.flags.ignore_permissions = True
	log.insert()
	log.db_set("log_file", os.path.join(log_dir(bench), f"{log.name}.log"), update_modified=False)
	frappe.db.commit()

	launch(bench, frappe.local.site, log.name)
	return log.name


def launch(bench, site, log_name):
	"""Start the update as a process of its own, outside the worker's process group."""
	env = bench_ops.command_env(bench)
	env.pop("ES_CENTRAL_FOREGROUND", None)
	with open(os.path.join(log_dir(bench), "launch.log"), "a", encoding="utf-8") as out:
		process = subprocess.Popen(
			[bench_ops.bench_python(bench), "-m", "es_central.runner", site, log_name],
			cwd=bench_ops.sites_dir(bench),
			env=env,
			stdin=subprocess.DEVNULL,
			stdout=out,
			stderr=subprocess.STDOUT,
			start_new_session=True,
			close_fds=True,
		)
	# The process forks once more and its first half exits at once; collect it.
	try:
		process.wait(timeout=15)
	except subprocess.TimeoutExpired:
		pass


def run_if_due():
	"""Scheduler entry point, called every five minutes."""
	import frappe
	from frappe.utils import get_datetime, now_datetime

	from es_central import scan

	settings = scan.get_settings()
	if not settings.auto_update:
		return
	# Several sites on one bench may have ES Central installed. Only one starts runs.
	if (settings.controller_site or "").strip() != frappe.local.site:
		return

	try:
		slot = updater.latest_slot(
			now_datetime(), settings.frequency, updater.parse_time(settings.update_time), settings.weekday
		)
	except bench_ops.OpsError:
		frappe.log_error(title="ES Central: the schedule is not valid")
		return
	last_slot = get_datetime(settings.last_slot) if settings.last_slot else None
	if last_slot and last_slot >= slot:
		return

	# Record the slot first, so a failing run is not retried every five minutes.
	frappe.db.set_single_value(SETTINGS, "last_slot", slot, update_modified=False)
	frappe.db.commit()

	if update_running():
		return
	scan.sync_apps(check_remote=True)
	due = frappe.get_all(
		APP,
		filters={"managed": 1, "update_mode": "Automatic", "status": "Update Available"},
		pluck="name",
	)
	if due:
		start_update(due, "Automatic")


def clear_old_logs():
	"""Scheduler entry point, daily."""
	import frappe
	from frappe.utils import add_days, now_datetime

	from es_central import scan

	settings = scan.get_settings()
	days = int(settings.keep_logs_days or 0)
	if days <= 0:
		return
	cutoff = add_days(now_datetime(), -days)
	for row in frappe.get_all(LOG, filters={"creation": ("<", cutoff)}, fields=["name", "log_file"]):
		if row.log_file and os.path.dirname(row.log_file) == log_dir(scan.bench_path()):
			with contextlib.suppress(OSError):
				os.remove(row.log_file)
		frappe.delete_doc(LOG, row.name, ignore_permissions=True, force=True)
	frappe.db.commit()


# ---------------------------------------------------------------- process side


@contextlib.contextmanager
def site_session(site):
	"""A short database session. Nothing stays connected while the bench is migrated or restarted."""
	import frappe

	frappe.init(site=site, sites_path=os.getcwd())
	frappe.connect()
	try:
		yield frappe
		frappe.db.commit()
	finally:
		frappe.destroy()


def store(site, log_name, values):
	with site_session(site) as frappe:
		frappe.db.set_value(LOG, log_name, values, update_modified=False)


def build_plan(frappe, bench, log):
	settings = frappe.get_single(SETTINGS)
	return {
		"bench": bench,
		"apps": [a for a in (log.apps_requested or "").split() if a],
		"token": {
			"token": settings.get_password("github_token", raise_exception=False) or "",
			"username": settings.git_username or "",
			"password": settings.get_password("git_password", raise_exception=False) or "",
			"host": settings.git_host or "",
		},
		"bench_command": bench_ops.find_bench_command(bench, settings.bench_command),
		"extra_path": settings.extra_path,
		"step_timeout": max(5, int(settings.step_timeout_minutes or 60)) * 60,
		"install_requirements": bool(settings.install_requirements),
		"build_assets": bool(settings.build_assets),
		"backup_before_migrate": bool(settings.backup_before_migrate),
		"migrate_all_sites": (settings.migrate_sites or "") == "All sites",
		"restart_after_update": bool(settings.restart_after_update),
		"restart_command": settings.restart_command,
		"discard_local_changes": bool(settings.discard_local_changes),
		"notify_email": settings.notify_email,
	}


def result_values(result):
	return {
		"apps_updated": "\n".join(result["updated"]),
		"summary": updater.summary_text(result),
		"error": "\n".join(result["errors"]),
		"suggested_fix": suggestions.as_text(result.get("suggestions")),
		"result_json": json.dumps({"apps": result["apps"], "sites": result["sites"]}),
	}


def finish(site, log_name, log_path, result, started):
	with site_session(site) as frappe:
		from frappe.utils import now_datetime

		values = result_values(result)
		values.update(
			{
				"status": result["status"],
				"finished": now_datetime(),
				"duration": round(time.time() - started),
				"current_step": "Done",
				"pending_status": "",
				"output": read_tail(log_path),
			}
		)
		frappe.db.set_value(LOG, log_name, values)
		frappe.db.commit()

		# Show the new commits in the console without waiting for the next check.
		try:
			from es_central import scan

			scan.sync_apps(check_remote=False)
			for entry in result["apps"]:
				if entry["status"] == updater.UPDATED and frappe.db.exists(APP, entry["app"]):
					doc = frappe.get_doc(APP, entry["app"])
					doc.remote_commit = entry["to"]
					doc.check_error = ""
					doc.last_updated = now_datetime()
					doc.status = scan.app_status(doc)
					doc.flags.ignore_permissions = True
					doc.save()
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="ES Central: could not refresh the app list after an update")
			frappe.db.commit()

		recipient = (frappe.db.get_single_value(SETTINGS, "notify_email") or "").strip()
		if recipient and result["errors"]:
			try:
				frappe.sendmail(
					recipients=[recipient],
					subject=f"ES Central: update on {site} - {result['status']}",
					message="<pre>"
					+ frappe.utils.escape_html(
						values["summary"]
						+ "\n\nErrors\n"
						+ values["error"]
						+ ("\n\nSuggested fix\n" + values["suggested_fix"] if values["suggested_fix"] else "")
					)
					+ "</pre>",
					delayed=False,
				)
			except Exception:
				frappe.log_error(title="ES Central: could not send the update email")
				frappe.db.commit()


def main(argv=None):
	args = list(sys.argv[1:] if argv is None else argv)
	if len(args) != 2:
		print("usage: python -m es_central.runner <site> <log name>   (run from the sites folder)")
		return 2
	site, log_name = args

	if not os.environ.get("ES_CENTRAL_FOREGROUND") and os.fork() > 0:
		# The first half returns to whoever started us. The second half carries on alone.
		os._exit(0)

	bench = os.path.dirname(os.path.abspath(os.getcwd()))
	log_path = os.path.join(log_dir(bench), f"{log_name}.log")
	started = time.time()

	lock = try_lock(bench)
	if lock is None:
		store(site, log_name, {"status": "Failed", "error": "Another update is running on this bench."})
		return 1

	try:
		with site_session(site) as frappe:
			log = frappe.get_doc(LOG, log_name)
			plan = build_plan(frappe, bench, log)
			frappe.db.set_value(LOG, log_name, {"status": "Running", "log_file": log_path}, update_modified=False)

		run = updater.Updater(
			plan, log_path, on_step=lambda label: store(site, log_name, {"current_step": label})
		)

		def before_restart(result):
			values = result_values(result)
			values.update({"pending_status": result["status"], "output": read_tail(log_path)})
			store(site, log_name, values)

		try:
			result = run.execute(before_restart=before_restart)
		except Exception:
			run.say("")
			run.say(traceback.format_exc())
			run.fail("unexpected", "The update stopped on an unexpected error. See the output.")
			result = run.result()
			result["status"] = updater.STATUS_FAILED

		finish(site, log_name, log_path, result, started)
		return 0 if not result["errors"] else 1
	except Exception:
		with open(log_path, "a", encoding="utf-8") as handle:
			handle.write("\n" + traceback.format_exc())
		with contextlib.suppress(Exception):
			store(
				site,
				log_name,
				{"status": "Failed", "error": "The update could not be recorded. See the output.", "output": read_tail(log_path)},
			)
		return 1
	finally:
		lock.close()


if __name__ == "__main__":
	sys.exit(main())
