frappe.listview_settings["ES Central App"] = {
	get_indicator(doc) {
		const colours = {
			"Up to Date": "green",
			"Update Available": "orange",
			"Check Failed": "red",
			"Not Checked": "gray",
			Pinned: "blue",
			"Not Managed": "gray",
			"No Git": "gray",
		};
		return [__(doc.status), colours[doc.status] || "gray", "status,=," + doc.status];
	},
};
