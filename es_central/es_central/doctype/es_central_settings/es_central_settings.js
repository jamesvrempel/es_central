frappe.ui.form.on("ES Central Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Open Console"), () => frappe.set_route("es-central-console"));
		frm.add_custom_button(__("Update Log"), () => frappe.set_route("List", "ES Central Update Log"));
	},
});
