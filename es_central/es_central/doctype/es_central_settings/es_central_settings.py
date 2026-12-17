import shlex

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from es_central import scan, updater
from es_central.bench_ops import HOST_NAME, OpsError

SCHEDULE_FIELDS = ("auto_update", "frequency", "update_time", "weekday")
SCOPE_FIELDS = ("github_owner", "manage_scope")


class ESCentralSettings(Document):
	def validate(self):
		self.bench_path = scan.bench_path()
		self.github_owner = (self.github_owner or "").strip().strip("/")
		if not self.controller_site:
			self.controller_site = frappe.local.site
		self.controller_site = self.controller_site.strip()
		self.git_username = (self.git_username or "").strip()
		self.git_host = (self.git_host or "").strip().lower() or "github.com"
		if not HOST_NAME.match(self.git_host):
			frappe.throw(
				_("'Login is for host' takes a host name only, for example github.com, without https:// or a path."),
				title=_("Check the settings"),
			)
		self.check_values()
		self.keep_or_reset_slot()

	def check_values(self):
		try:
			updater.parse_time(self.update_time)
		except OpsError as exc:
			frappe.throw(str(exc), title=_("Check the settings"))
		if self.restart_after_update:
			try:
				parts = shlex.split(self.restart_command or "")
			except ValueError:
				parts = []
			if not parts:
				frappe.throw(_("Enter a restart command, for example: bench restart"), title=_("Check the settings"))
		for field in ("step_timeout_minutes", "keep_logs_days"):
			if int(self.get(field) or 0) < 0:
				frappe.throw(_("{0} cannot be negative.").format(self.meta.get_label(field)))

	def keep_or_reset_slot(self):
		"""last_slot belongs to the scheduler. A new schedule starts counting from now,
		so turning automatic updates on never starts a run straight away."""
		before = self.get_doc_before_save()
		changed = not before or any(str(before.get(f) or "") != str(self.get(f) or "") for f in SCHEDULE_FIELDS)
		if changed and self.auto_update:
			self.last_slot = updater.latest_slot(
				now_datetime(), self.frequency, updater.parse_time(self.update_time), self.weekday
			)
		elif before:
			self.last_slot = frappe.db.get_single_value(self.doctype, "last_slot")

	def on_update(self):
		before = self.get_doc_before_save()
		if before and all((before.get(f) or "") == (self.get(f) or "") for f in SCOPE_FIELDS):
			return
		# Which apps count as managed has changed.
		try:
			scan.sync_apps(check_remote=False)
		except Exception:
			frappe.log_error(title="ES Central: could not re-read the apps after a settings change")
