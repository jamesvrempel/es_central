frappe.ui.form.on("ES Central App", {
	refresh(frm) {
		frm.add_custom_button(__("Open Console"), () => frappe.set_route("es-central-console"));
		if (frm.doc.managed && frm.doc.branch) {
			frm.add_custom_button(__("Update Now"), () => {
				frappe.confirm(
					__("Update {0} now? Sites that use it are migrated and the bench is restarted.", [frm.doc.app_name.bold()]),
					() =>
						frappe.call({
							method: "es_central.api.update_apps",
							args: { apps: [frm.doc.app_name] },
							freeze: true,
							callback: (r) => r.message && frappe.set_route("es-central-console"),
						})
				);
			}).addClass("btn-primary");
		}
	},
});
