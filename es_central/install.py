import frappe


def after_install():
	"""Name this site as the one that starts automatic updates, and read the apps on the bench."""
	from es_central import scan

	settings = scan.get_settings()
	if not settings.controller_site:
		settings.controller_site = frappe.local.site
		settings.flags.ignore_permissions = True
		settings.save()
	try:
		# Local only: no network and no other site is asked during the install.
		scan.sync_apps(check_remote=False)
	except Exception:
		frappe.log_error(title="ES Central: first read of the bench failed")
