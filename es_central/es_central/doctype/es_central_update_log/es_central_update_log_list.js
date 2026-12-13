frappe.listview_settings["ES Central Update Log"] = {
	get_indicator(doc) {
		const colours = {
			Success: "green",
			"Nothing to Update": "gray",
			"Completed with Errors": "orange",
			Failed: "red",
			Running: "blue",
			Queued: "blue",
		};
		return [__(doc.status), colours[doc.status] || "gray", "status,=," + doc.status];
	},
};
