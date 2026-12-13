app_name = "es_central"
app_title = "ES Central"
app_publisher = "Enterprise Systems AU"
app_description = "Central console for ES ERP applications: what is installed on each site of the bench, and updates from GitHub."
app_email = "accounts@enterprisesystems.com.au"
app_license = "mit"

add_to_apps_screen = [
	{
		"name": "es_central",
		"logo": "/assets/es_central/images/logo.svg",
		"title": "ES Central",
		"route": "/app/es-central-console",
		"has_permission": "es_central.api.has_app_permission",
	}
]

after_install = "es_central.install.after_install"

scheduler_events = {
	"cron": {
		# Checks whether an automatic update is due. The schedule itself is set on the settings page.
		"*/5 * * * *": ["es_central.runner.run_if_due"],
	},
	"hourly": ["es_central.scan.hourly_check"],
	"daily": ["es_central.runner.clear_old_logs"],
}
