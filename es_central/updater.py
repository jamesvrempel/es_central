"""The update itself: pull, install requirements, build, back up, migrate, restart.

Like bench_ops, this file does not import frappe. runner.py feeds it a plan
and stores what it reports.
"""

import datetime
import os
import shlex
import subprocess

from es_central import bench_ops, suggestions
from es_central.bench_ops import OpsError

UPDATED = "Updated"
UP_TO_DATE = "Up to date"
SKIPPED = "Skipped"
FAILED = "Failed"

STATUS_SUCCESS = "Success"
STATUS_NOTHING = "Nothing to Update"
STATUS_PARTIAL = "Completed with Errors"
STATUS_FAILED = "Failed"


class Updater:
	"""Runs one update.

	plan:
	    bench                  path of the bench
	    apps                   app names to update, in order
	    token                  the login for the remotes: a GitHub token, or a dict (see bench_ops.login_details)
	    bench_command          path of the bench tool, or None
	    extra_path             extra folders for PATH
	    step_timeout           seconds one command may take
	    install_requirements   bool
	    build_assets           bool
	    backup_before_migrate  bool
	    migrate_all_sites      bool
	    restart_after_update   bool
	    restart_command        e.g. "bench restart"
	    discard_local_changes  bool
	"""

	def __init__(self, plan, log_path, on_step=None):
		self.plan = plan
		self.bench = plan["bench"]
		self.log_path = log_path
		self.on_step = on_step or (lambda label: None)
		self.env = bench_ops.command_env(self.bench, plan.get("extra_path"))
		self.timeout = int(plan.get("step_timeout") or 3600)
		self.app_results = []
		self.site_results = []
		self.errors = []
		self.suggestions = []
		# (app, commit before the update) for every app this run moved forward.
		self.moved = []
		self.restarted = None

	# ------------------------------------------------------------ log

	def say(self, text=""):
		with open(self.log_path, "a", encoding="utf-8") as handle:
			handle.write(text.rstrip("\n") + "\n")

	def step(self, label):
		self.say("")
		self.say(f"=== {datetime.datetime.now():%H:%M:%S}  {label}")
		try:
			self.on_step(label)
		except Exception as exc:  # the progress note must never stop the update
			self.say(f"(could not store progress: {exc})")

	def run(self, command, cwd=None):
		"""Run a command with its output going straight to the log. Returns the exit code."""
		self.say("$ " + " ".join(shlex.quote(part) for part in command))
		try:
			with open(self.log_path, "a", encoding="utf-8") as handle:
				result = subprocess.run(
					command,
					cwd=cwd or self.bench,
					env=self.env,
					stdout=handle,
					stderr=subprocess.STDOUT,
					stdin=subprocess.DEVNULL,
					timeout=self.timeout,
					check=False,
				)
		except subprocess.TimeoutExpired:
			self.say(f"Stopped: no result after {self.timeout // 60} minutes.")
			return 124
		except OSError as exc:
			self.say(f"Could not start: {exc}")
			return 127
		if result.returncode != 0:
			self.say(f"(exit code {result.returncode})")
		return result.returncode

	def fail(self, code, problem, **details):
		"""Record a failure together with what to try about it."""
		self.errors.append(problem)
		ctx = {
			"bench": self.bench,
			"has_token": bench_ops.has_login(self.plan.get("token")),
			"uses_password": bool(bench_ops.login_details(self.plan.get("token"))["username"]),
			"has_bench_command": bool(self.plan.get("bench_command")),
			"restart_command": (self.plan.get("restart_command") or "bench restart").strip(),
			"updated": list(self.moved),
		}
		ctx.update(details)
		text = suggestions.suggest(code, ctx)
		self.suggestions.append({"code": code, "problem": problem, "suggestion": text})
		if text:
			self.say("Suggested fix:")
			for line in text.splitlines():
				self.say("  " + line)

	@staticmethod
	def code_for(exit_code, default):
		return "timeout" if exit_code == 124 else default

	def site_command(self, site, *args):
		python = bench_ops.bench_python(self.bench)
		return self.run(
			[python, "-m", "frappe.utils.bench_helper", "frappe", "--site", site, *args],
			cwd=bench_ops.sites_dir(self.bench),
		)

	# ------------------------------------------------------------ steps

	def execute(self, before_restart=None):
		self.say(f"ES Central update, started {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")
		self.say(f"Bench: {self.bench}")
		self.say("Apps: " + (", ".join(self.plan["apps"]) or "-"))

		updated = self.pull_apps()
		if not updated:
			self.say("")
			self.say("No app changed, so nothing was built, migrated or restarted.")
			return self.result()

		if self.plan.get("install_requirements"):
			self.install_requirements(updated)
		if self.plan.get("build_assets"):
			self.build(updated)
		self.migrate(updated)
		if self.plan.get("restart_after_update"):
			# Under systemd the restart can end this process too, so hand over
			# what is known so far before starting it.
			if before_restart:
				try:
					before_restart(self.result(final=False))
				except Exception as exc:
					self.say(f"(could not store the result before the restart: {exc})")
			self.restart()
		return self.result()

	def pull_apps(self):
		updated = []
		on_bench = set(bench_ops.list_bench_apps(self.bench))
		for app in self.plan["apps"]:
			self.step(f"Fetching {app}")
			entry = {"app": app, "status": SKIPPED, "from": "", "to": "", "message": ""}
			self.app_results.append(entry)
			if app not in on_bench:
				entry["message"] = "Not on this bench."
				self.say(entry["message"])
				continue
			info = {}
			try:
				info = bench_ops.app_info(self.bench, app, env=self.env)
				old, new = bench_ops.pull_app(
					self.bench,
					info,
					token=self.plan.get("token"),
					env=self.env,
					discard_local_changes=bool(self.plan.get("discard_local_changes")),
					log=self.say,
				)
			except OpsError as exc:
				entry["status"] = FAILED
				entry["message"] = str(exc)
				self.say(f"Failed: {exc}")
				self.fail(exc.code, f"{app}: {exc}", **self.app_details(app, info))
				continue
			except subprocess.TimeoutExpired:
				entry["status"] = FAILED
				entry["message"] = "git did not answer in time."
				self.say("Failed: " + entry["message"])
				self.fail("network", f"{app}: {entry['message']}", **self.app_details(app, info))
				continue
			entry["from"], entry["to"] = old, new
			if old == new:
				entry["status"] = UP_TO_DATE
				self.say(f"Already at the newest commit ({new[:8]}).")
			else:
				entry["status"] = UPDATED
				updated.append(app)
				self.moved.append((app, old))
				self.say(f"Updated {old[:8]} -> {new[:8]}")
		return updated

	@staticmethod
	def app_details(app, info):
		url = info.get("remote_url") or ""
		owner, repo = info.get("owner"), info.get("repo")
		return {
			"app": app,
			"branch": info.get("branch"),
			"remote": info.get("remote"),
			"repo": f"{owner}/{repo}" if owner and repo else "",
			"uses_ssh": bool(url) and not url.startswith("http"),
		}

	def install_requirements(self, apps):
		self.step("Installing requirements")
		bench_command = self.plan.get("bench_command")
		if bench_command:
			code = self.run([bench_command, "setup", "requirements", *apps])
		else:
			self.say("The bench command was not found, so Python packages are installed with pip and node packages are skipped.")
			python = bench_ops.bench_python(self.bench)
			code = 0
			for app in apps:
				code = code or self.run(
					[python, "-m", "pip", "install", "--quiet", "--upgrade", "-e", bench_ops.app_dir(self.bench, app)]
				)
		if code != 0:
			self.fail(self.code_for(code, "requirements"), "Installing requirements failed.", app=" ".join(apps))

	def build(self, apps):
		python = bench_ops.bench_python(self.bench)
		for app in apps:
			if not os.path.isdir(os.path.join(bench_ops.app_dir(self.bench, app), app, "public")):
				continue
			self.step(f"Building assets for {app}")
			code = self.run(
				[python, "-m", "frappe.utils.bench_helper", "frappe", "build", "--app", app],
				cwd=bench_ops.sites_dir(self.bench),
			)
			if code != 0:
				self.fail(self.code_for(code, "build"), f"Building assets for {app} failed.", app=app)

	def migrate(self, updated):
		self.step("Reading the sites")
		changed = set(updated)
		targets = []
		for site in bench_ops.list_sites(self.bench):
			apps, error = bench_ops.site_apps(self.bench, site, env=self.env)
			if error:
				self.say(f"{site}: could not read its apps ({error}). It will be migrated to be safe.")
				targets.append(site)
			elif self.plan.get("migrate_all_sites") or changed.intersection(apps):
				targets.append(site)
			else:
				self.say(f"{site}: uses none of the updated apps, left alone.")

		for site in targets:
			entry = {"site": site, "status": STATUS_SUCCESS, "message": ""}
			self.site_results.append(entry)
			if self.plan.get("backup_before_migrate"):
				self.step(f"Backing up {site}")
				code = self.site_command(site, "backup")
				if code != 0:
					entry["status"] = FAILED
					entry["message"] = "Backup failed, so the site was not migrated."
					self.fail(self.code_for(code, "backup"), f"{site}: {entry['message']}", site=site)
					continue
			self.step(f"Migrating {site}")
			code = self.site_command(site, "migrate")
			if code != 0:
				entry["status"] = FAILED
				entry["message"] = "Migrate failed. See the output."
				self.fail(self.code_for(code, "migrate"), f"{site}: migrate failed.", site=site)

	def restart(self):
		self.step("Restarting the bench")
		text = (self.plan.get("restart_command") or "bench restart").strip()
		try:
			command = shlex.split(text)
		except ValueError as exc:
			self.restarted = False
			self.fail("restart_command", f"The restart command could not be read: {exc}")
			return
		if command and command[0] == "bench":
			if not self.plan.get("bench_command"):
				self.restarted = False
				self.say("The bench command was not found. Set its path in ES Central Settings.")
				self.fail("no_bench_command", "Restart failed: the bench command was not found.")
				return
			command[0] = self.plan["bench_command"]
		code = self.run(command)
		self.restarted = code == 0
		if code != 0:
			self.fail(
				self.code_for(code, "restart"),
				"Restart failed. The new code is in place but the running processes still use the old code "
				"until the bench is restarted.",
			)

	# ------------------------------------------------------------ result

	def result(self, final=True):
		updated = [r["app"] for r in self.app_results if r["status"] == UPDATED]
		failed_apps = [r for r in self.app_results if r["status"] == FAILED]
		if not self.errors:
			status = STATUS_SUCCESS if updated else STATUS_NOTHING
		elif updated or (failed_apps and len(failed_apps) < len(self.app_results)):
			status = STATUS_PARTIAL
		else:
			status = STATUS_FAILED
		if final:
			self.say("")
			self.say(f"Finished {datetime.datetime.now():%Y-%m-%d %H:%M:%S}: {status}")
			for error in self.errors:
				self.say(f"  - {error}")
		return {
			"status": status,
			"updated": updated,
			"apps": self.app_results,
			"sites": self.site_results,
			"errors": self.errors,
			"suggestions": self.suggestions,
			"restarted": self.restarted,
		}


def summary_text(result):
	"""A short plain account of a run, for the log record and the email."""
	lines = []
	for entry in result["apps"]:
		line = f"{entry['app']}: {entry['status']}"
		if entry["status"] == UPDATED:
			line += f" ({entry['from'][:8]} -> {entry['to'][:8]})"
		elif entry["message"] and entry["status"] != FAILED:
			# A failure's message is in the errors; here only the outcome.
			line += f" - {entry['message'].splitlines()[0]}"
		lines.append(line)
	for entry in result["sites"]:
		line = f"Site {entry['site']}: " + ("migrated" if entry["status"] == STATUS_SUCCESS else "Failed")
		lines.append(line)
	if result["restarted"] is True:
		lines.append("Bench restarted.")
	elif result["restarted"] is False:
		lines.append("Bench was NOT restarted.")
	return "\n".join(lines)


def latest_slot(now, frequency, at=None, weekday=None):
	"""The most recent moment at or before `now` when an automatic update was due."""
	at = at or datetime.time(2, 0)
	if frequency == "Hourly":
		slot = now.replace(minute=at.minute, second=0, microsecond=0)
		return slot if slot <= now else slot - datetime.timedelta(hours=1)
	slot = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
	if slot > now:
		slot -= datetime.timedelta(days=1)
	if frequency == "Weekly":
		days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
		wanted = days.index(weekday) if weekday in days else 6
		slot -= datetime.timedelta(days=(slot.weekday() - wanted) % 7)
	return slot


def parse_time(value):
	"""A Time field arrives as text, a timedelta or a time."""
	if isinstance(value, datetime.time):
		return value
	if isinstance(value, datetime.timedelta):
		seconds = int(value.total_seconds()) % 86400
		return datetime.time(seconds // 3600, (seconds % 3600) // 60)
	text = str(value or "").strip()
	if not text:
		return datetime.time(2, 0)
	parts = text.split(":")
	try:
		return datetime.time(int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
	except (ValueError, IndexError) as exc:
		raise OpsError(f"'{text}' is not a time.") from exc
