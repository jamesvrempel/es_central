frappe.pages["es-central-console"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("ES Central"),
		single_column: true,
	});
	wrapper.es_central = new ESCentralConsole(page);
};

frappe.pages["es-central-console"].on_page_show = function (wrapper) {
	if (wrapper.es_central) wrapper.es_central.load();
};

const ESC_STATUS_COLOURS = {
	"Up to Date": "green",
	"Update Available": "orange",
	"Check Failed": "red",
	"Not Checked": "gray",
	Pinned: "blue",
	"Not Managed": "gray",
	"No Git": "gray",
	Success: "green",
	"Nothing to Update": "gray",
	"Completed with Errors": "orange",
	Failed: "red",
	Running: "blue",
	Queued: "blue",
};

class ESCentralConsole {
	constructor(page) {
		this.page = page;
		this.data = null;
		this.selected = new Set();
		this.shown_run = null;
		this.timer = null;
		this.esc = frappe.utils.escape_html;

		this.page.set_primary_action(__("Update Selected"), () => this.update_selected(), "refresh");
		this.page.set_secondary_action(__("Check for Updates"), () => this.rescan());
		this.page.add_menu_item(__("Repository Login"), () => this.login_prompt());
		this.page.add_menu_item(__("Settings"), () => frappe.set_route("Form", "ES Central Settings"));
		this.page.add_menu_item(__("Update Log"), () => frappe.set_route("List", "ES Central Update Log"));
		this.page.add_menu_item(__("Applications"), () => frappe.set_route("List", "ES Central App"));
		this.page.add_menu_item(__("Sites"), () => frappe.set_route("List", "ES Central Site"));

		this.body = $(`
			<div class="es-central">
				<style>
					.es-central .esc-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 16px; }
					.es-central .esc-tile { border: 1px solid var(--border-color); border-radius: var(--border-radius-md); padding: 12px 14px; background: var(--card-bg); }
					.es-central .esc-tile .n { font-size: 22px; font-weight: 600; line-height: 1.2; }
					.es-central .esc-tile .l { color: var(--text-muted); font-size: var(--text-sm); }
					.es-central .esc-card { border: 1px solid var(--border-color); border-radius: var(--border-radius-md); background: var(--card-bg); margin-bottom: 16px; overflow: hidden; }
					.es-central .esc-card > h5 { margin: 0; padding: 12px 14px; border-bottom: 1px solid var(--border-color); display: flex; justify-content: space-between; align-items: center; }
					.es-central .esc-scroll { overflow-x: auto; }
					.es-central table { margin: 0; font-size: var(--text-sm); }
					.es-central table th { color: var(--text-muted); font-weight: 500; white-space: nowrap; }
					.es-central table td { vertical-align: middle; }
					.es-central .esc-muted { color: var(--text-muted); }
					.es-central .esc-mono { font-family: var(--font-family-monospace, monospace); font-size: 12px; }
					.es-central .esc-note { padding: 10px 14px; border-radius: var(--border-radius-md); background: var(--subtle-fg); margin-bottom: 12px; font-size: var(--text-sm); }
					.es-central .esc-output { margin: 0; padding: 12px 14px; max-height: 360px; overflow: auto; font-size: 12px; white-space: pre-wrap; word-break: break-word; background: var(--subtle-fg); border: 0; border-radius: 0; }
					.es-central .esc-fix { margin: 10px 14px; padding: 10px 14px; border-left: 3px solid var(--orange-500, #e86c13); background: var(--subtle-fg); border-radius: var(--border-radius-sm); font-size: var(--text-sm); }
					.es-central .esc-fix h6 { margin: 0 0 6px; font-weight: 600; }
					.es-central .esc-fix .p { font-weight: 600; margin-top: 10px; }
					.es-central .esc-fix .p:first-of-type { margin-top: 0; }
					.es-central .esc-fix .t { margin-top: 4px; }
					.es-central .esc-fix .c { display: flex; gap: 8px; align-items: flex-start; margin: 4px 0; padding: 5px 8px; background: var(--card-bg); border: 1px solid var(--border-color); border-radius: var(--border-radius-sm); }
					.es-central .esc-fix .c code { flex: 1; background: none; padding: 0; color: var(--text-color); white-space: pre-wrap; word-break: break-all; font-size: 12px; }
					.es-central .esc-fix .c a { font-size: 12px; white-space: nowrap; }
					.es-central .esc-chip { display: inline-block; padding: 1px 7px; margin: 1px 3px 1px 0; border-radius: 10px; background: var(--subtle-fg); font-size: 12px; white-space: nowrap; }
					.es-central .esc-chip.es { background: var(--bg-blue, #e2f0fb); }
					.es-central select.esc-mode { width: 112px; height: 26px; padding: 0 6px; font-size: 12px; }
				</style>
				<div class="esc-notes"></div>
				<div class="esc-tiles"></div>
				<div class="esc-run"></div>
				<div class="esc-card">
					<h5><span>${__("Applications")}</span><span class="esc-muted esc-bench" style="font-weight:400;font-size:12px"></span></h5>
					<div class="esc-scroll esc-apps"></div>
				</div>
				<div class="esc-card">
					<h5><span>${__("Sites")}</span></h5>
					<div class="esc-scroll esc-sites"></div>
				</div>
			</div>`).appendTo(this.page.main);

		this.body.on("change", ".esc-pick", (e) => {
			const app = $(e.currentTarget).data("app");
			e.currentTarget.checked ? this.selected.add(app) : this.selected.delete(app);
		});
		this.body.on("change", ".esc-pick-all", (e) => {
			this.selected = new Set(e.currentTarget.checked ? this.updatable().map((a) => a.name) : []);
			this.render_apps();
		});
		this.body.on("change", ".esc-mode", (e) => this.set_mode($(e.currentTarget).data("app"), e.currentTarget.value));
		this.body.on("click", ".esc-update-one", (e) => this.confirm_update([$(e.currentTarget).data("app")]));
		this.body.on("click", ".esc-login", (e) => {
			e.preventDefault();
			this.login_prompt();
		});
		this.body.on("click", ".esc-copy", (e) => {
			e.preventDefault();
			frappe.utils.copy_to_clipboard($(e.currentTarget).siblings("code").text());
		});
		this.body.on("click", ".esc-update-all", () => this.confirm_update(this.with_updates().map((a) => a.name)));
	}

	// ------------------------------------------------------------ data

	load() {
		return frappe.call({ method: "es_central.api.get_console" }).then((r) => {
			this.data = r.message;
			if (!this.data.scanned && !this.data.scan_running && !this.first_scan_done) {
				this.first_scan_done = true;
				this.rescan(true);
			}
			if (this.data.active_run) {
				this.shown_run = this.data.active_run.name;
			} else if (!this.shown_run && !this.opened && this.data.recent_runs.length) {
				// On opening the page, show how the last run went.
				this.shown_run = this.data.recent_runs[0].name;
				this.poll_run();
			}
			this.opened = true;
			this.render();
			this.schedule();
		}, () => {
			// The bench restarts at the end of an update, so a call can fail for a moment. Try again.
			clearTimeout(this.timer);
			if (frappe.get_route()[0] === "es-central-console") {
				this.timer = setTimeout(() => {
					this.load();
					if (this.shown_run) this.poll_run();
				}, 5000);
			}
		});
	}

	schedule() {
		clearTimeout(this.timer);
		if (frappe.get_route()[0] !== "es-central-console") return;
		const busy = this.data && (this.data.scan_running || this.data.active_run);
		if (!busy) return;
		this.timer = setTimeout(() => {
			this.load();
			if (this.shown_run) this.poll_run();
		}, 3000);
	}

	updatable() {
		return (this.data.apps || []).filter((a) => a.managed && a.branch);
	}

	with_updates() {
		return this.updatable().filter((a) => a.status === "Update Available");
	}

	// ------------------------------------------------------------ actions

	rescan(quiet) {
		frappe.call({ method: "es_central.api.rescan", args: { check_remote: 1 } }).then(() => {
			if (!quiet) frappe.show_alert({ message: __("Reading the bench and checking GitHub..."), indicator: "blue" });
			this.load();
		});
	}

	set_mode(app, mode) {
		frappe
			.call({ method: "es_central.api.set_update_mode", args: { app, mode } })
			.then(() => {
				frappe.show_alert({ message: __("{0}: {1} updates", [app, mode.toLowerCase()]), indicator: "green" });
				this.load();
			})
			.catch(() => this.load());
	}

	update_selected() {
		const apps = this.updatable()
			.map((a) => a.name)
			.filter((name) => this.selected.has(name));
		if (!apps.length) {
			frappe.msgprint(__("Tick the applications to update first."));
			return;
		}
		this.confirm_update(apps);
	}

	confirm_update(apps) {
		if (!apps.length) return;
		if (this.data.active_run) {
			frappe.msgprint(__("An update is already running."));
			return;
		}
		const s = this.data.settings;
		const restart = s.restart_after_update
			? __("Sites that use these apps are migrated, then the bench is restarted. Users are interrupted for a moment.")
			: __("Sites that use these apps are migrated. The bench is not restarted (see Settings).");
		frappe.confirm(
			`<p>${__("Update these applications from GitHub?")}</p><p><b>${apps.map(this.esc).join(", ")}</b></p><p class="text-muted">${restart}</p>`,
			() =>
				frappe.call({ method: "es_central.api.update_apps", args: { apps }, freeze: true }).then((r) => {
					this.selected.clear();
					this.shown_run = r.message.log;
					this.load().then(() => this.poll_run());
				})
		);
	}

	login_prompt() {
		// Asks for the repository login once and saves it in ES Central Settings,
		// where the password is stored encrypted.
		const s = (this.data && this.data.settings) || {};
		const dialog = new frappe.ui.Dialog({
			title: __("Repository Login"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p class="text-muted small">${__("Saved in ES Central Settings and used for every check and update of the private repositories. The password is stored encrypted and is sent only to the host below.")}</p>`,
				},
				{ fieldname: "host", fieldtype: "Data", label: __("Host"), reqd: 1, default: s.git_host || "github.com" },
				{ fieldname: "username", fieldtype: "Data", label: __("Username"), reqd: 1, default: s.git_username || s.github_owner || "" },
				{
					fieldname: "password",
					fieldtype: "Password",
					label: __("Password or token"),
					reqd: s.has_password ? 0 : 1,
					description: s.has_password
						? __("A password is saved. Leave empty to keep it.")
						: __("GitHub does not accept the account password for git. For github.com, paste a personal access token here."),
				},
			],
			primary_action_label: __("Save and Check"),
			primary_action: (values) => {
				frappe
					.call({ method: "es_central.api.save_login", type: "POST", args: values, freeze: true })
					.then(() => {
						dialog.hide();
						frappe.show_alert({ message: __("Login saved. Checking the repositories..."), indicator: "green" });
						this.load();
					});
			},
		});
		if (s.has_password || s.git_username) {
			dialog.set_secondary_action_label(__("Remove Saved Login"));
			dialog.set_secondary_action(() => {
				frappe.call({ method: "es_central.api.clear_login", type: "POST", freeze: true }).then(() => {
					dialog.hide();
					frappe.show_alert({ message: __("Saved login removed."), indicator: "orange" });
					this.load();
				});
			});
		}
		dialog.show();
	}

	poll_run() {
		if (!this.shown_run) return;
		frappe.call({ method: "es_central.api.get_run", args: { name: this.shown_run } }).then((r) => {
			this.render_run(r.message);
		});
	}

	// ------------------------------------------------------------ render

	pill(status) {
		return `<span class="indicator-pill ${ESC_STATUS_COLOURS[status] || "gray"}">${this.esc(__(status))}</span>`;
	}

	short(commit) {
		return commit ? `<span class="esc-mono">${this.esc(commit.slice(0, 8))}</span>` : `<span class="esc-muted">-</span>`;
	}

	when(value) {
		return value ? `<span title="${this.esc(value)}">${this.esc(frappe.datetime.prettyDate(value))}</span>` : `<span class="esc-muted">-</span>`;
	}

	render() {
		this.render_notes();
		this.render_tiles();
		this.render_apps();
		this.render_sites();
		if (!this.shown_run) this.body.find(".esc-run").empty();
		this.body.find(".esc-bench").text(this.data.bench_path);
	}

	render_notes() {
		const d = this.data;
		const s = d.settings;
		const notes = [];
		const settings_link = `<a href="/app/es-central-settings">${__("Settings")}</a>`;
		if (d.scan_running) notes.push(__("Reading the bench and checking GitHub..."));
		if (!s.has_token && d.apps.some((a) => a.status === "Check Failed")) {
			notes.push(__("Some checks failed and no login is set. Private repositories need one: {0}.", [`<a href="#" class="esc-login">${__("enter the repository login")}</a>`]));
		} else if (s.has_token && d.apps.some((a) => a.status === "Check Failed" && /login|not found/i.test(a.check_error || ""))) {
			notes.push(__("The saved login was not accepted for some repositories: {0}.", [`<a href="#" class="esc-login">${__("change the repository login")}</a>`]));
		}
		if (s.restart_after_update && !s.bench_command && /^\s*bench\b/.test(s.restart_command || "bench")) {
			notes.push(__("The bench command was not found on this server, so the restart step would fail. Set its path in {0}.", [settings_link]));
		}
		const automatic = d.apps.filter((a) => a.update_mode === "Automatic").length;
		if (s.auto_update) {
			const at = (s.update_time || "").slice(0, 5);
			const when = s.frequency === "Weekly" ? __("weekly on {0} at {1}", [s.weekday, at]) : s.frequency === "Hourly" ? __("hourly") : __("daily at {0}", [at]);
			let text = __("Automatic updates are on ({0}) for {1} application(s).", [when, automatic]);
			if (s.controller_site && s.controller_site !== d.site) {
				text += " " + __("They are started from {0}, not from this site.", [this.esc(s.controller_site)]);
			}
			notes.push(text);
		} else if (automatic) {
			notes.push(__("{0} application(s) are set to Automatic, but automatic updates are turned off in {1}.", [automatic, settings_link]));
		}
		this.body.find(".esc-notes").html(notes.map((n) => `<div class="esc-note">${n}</div>`).join(""));
	}

	render_tiles() {
		const d = this.data;
		const managed = d.apps.filter((a) => a.managed).length;
		const last = d.recent_runs[0];
		const tiles = [
			[d.apps.length, __("Applications on the bench")],
			[managed, __("Managed by ES Central")],
			[this.with_updates().length, __("Updates available")],
			[d.sites.length, __("Sites")],
			[last ? this.pill(last.status) : "-", last ? __("Last update, {0}", [frappe.datetime.prettyDate(last.started)]) : __("No update run yet")],
		];
		this.body.find(".esc-tiles").html(tiles.map(([n, l]) => `<div class="esc-tile"><div class="n">${n}</div><div class="l">${this.esc(l)}</div></div>`).join(""));
	}

	render_apps() {
		const apps = this.data.apps;
		if (!apps.length) {
			this.body.find(".esc-apps").html(`<div class="esc-muted" style="padding:14px">${this.data.scan_running ? __("Reading the bench...") : __("Nothing read yet. Press Check for Updates.")}</div>`);
			return;
		}
		const updatable = this.updatable();
		const all_picked = updatable.length && updatable.every((a) => this.selected.has(a.name));
		const busy = !!this.data.active_run;
		const rows = apps.map((a) => {
			const can = a.managed && a.branch;
			const title = a.app_title && a.app_title !== a.name ? `<div class="esc-muted">${this.esc(a.name)}</div>` : "";
			const name = a.repository ? `<a href="${this.esc(a.repository)}" target="_blank" rel="noopener">${this.esc(a.app_title || a.name)}</a>` : this.esc(a.app_title || a.name);
			let status = this.pill(a.status);
			if (a.local_changes) status += ` <span class="indicator-pill yellow" title="${this.esc(__("Files of this app were changed on the server and not committed."))}">${__("Local changes")}</span>`;
			if (a.check_error) status += `<div class="esc-muted" style="max-width:260px">${this.esc(a.check_error)}</div>`;
			const commits = a.status === "Update Available" ? `${this.short(a.current_commit)} &rarr; ${this.short(a.remote_commit)}` : this.short(a.current_commit);
			const mode = can
				? `<select class="form-control esc-mode" data-app="${this.esc(a.name)}">${["Manual", "Automatic"].map((m) => `<option value="${m}" ${a.update_mode === m ? "selected" : ""}>${__(m)}</option>`).join("")}</select>`
				: `<span class="esc-muted">-</span>`;
			const action = can
				? `<button class="btn btn-xs ${a.status === "Update Available" ? "btn-primary" : "btn-default"} esc-update-one" data-app="${this.esc(a.name)}" ${busy ? "disabled" : ""}>${__("Update")}</button>`
				: "";
			return `<tr>
				<td>${can ? `<input type="checkbox" class="esc-pick" data-app="${this.esc(a.name)}" ${this.selected.has(a.name) ? "checked" : ""}>` : ""}</td>
				<td>${name}${title}</td>
				<td>${this.esc(a.installed_version || "-")}</td>
				<td>${this.esc(a.branch || "-")}</td>
				<td title="${this.esc(a.commit_message || "")}">${commits}<div class="esc-muted">${a.commit_date ? this.esc(frappe.datetime.prettyDate(a.commit_date)) : ""}</div></td>
				<td>${status}</td>
				<td title="${this.esc((a.sites || "").split("\n").join(", "))}">${a.site_count || 0}</td>
				<td>${this.when(a.last_checked)}</td>
				<td>${mode}</td>
				<td class="text-right">${action}</td>
			</tr>`;
		});
		const pending = this.with_updates().length;
		this.body.find(".esc-apps").html(`
			<table class="table">
				<thead><tr>
					<th><input type="checkbox" class="esc-pick-all" ${all_picked ? "checked" : ""}></th>
					<th>${__("Application")}</th><th>${__("Version")}</th><th>${__("Branch")}</th><th>${__("Commit")}</th>
					<th>${__("Status")}</th><th>${__("Sites")}</th><th>${__("Checked")}</th><th>${__("Updates")}</th>
					<th class="text-right">${pending ? `<button class="btn btn-xs btn-primary esc-update-all" ${busy ? "disabled" : ""}>${__("Update All ({0})", [pending])}</button>` : ""}</th>
				</tr></thead>
				<tbody>${rows.join("")}</tbody>
			</table>`);
	}

	render_sites() {
		const managed = new Set(this.data.apps.filter((a) => a.managed).map((a) => a.name));
		const rows = this.data.sites.map((s) => {
			const apps = (s.apps || "").split("\n").filter(Boolean);
			const chips = apps.map((a) => `<span class="esc-chip ${managed.has(a) ? "es" : ""}">${this.esc(a)}</span>`).join("");
			const error = s.scan_error ? `<div class="text-danger">${this.esc(s.scan_error)}</div>` : "";
			return `<tr>
				<td style="white-space:nowrap"><a href="/app/es-central-site/${encodeURIComponent(s.name)}">${this.esc(s.name)}</a>${s.is_current ? ` <span class="indicator-pill blue">${__("this site")}</span>` : ""}</td>
				<td>${s.app_count || 0}</td>
				<td>${chips}${error}</td>
				<td style="white-space:nowrap">${this.when(s.last_scanned)}</td>
			</tr>`;
		});
		this.body.find(".esc-sites").html(
			rows.length
				? `<table class="table"><thead><tr><th>${__("Site")}</th><th>${__("Apps")}</th><th>${__("Installed applications")}</th><th>${__("Read")}</th></tr></thead><tbody>${rows.join("")}</tbody></table>`
				: `<div class="esc-muted" style="padding:14px">${__("No sites read yet.")}</div>`
		);
	}

	fix_html(text) {
		// Blocks are separated by an empty line. The first line of a block is the problem,
		// lines starting with "$ " are commands, the rest is explanation.
		if (!text) return "";
		const blocks = text.split(/\n\s*\n/).map((block) => {
			const lines = block.split("\n").filter((line) => line.trim());
			return lines
				.map((line, index) => {
					if (index === 0) return `<div class="p">${this.esc(line)}</div>`;
					if (line.startsWith("$ ")) {
						return `<div class="c"><code>${this.esc(line.slice(2))}</code><a href="#" class="esc-copy">${__("Copy")}</a></div>`;
					}
					return `<div class="t">${this.esc(line)}</div>`;
				})
				.join("");
		});
		const login = /login|token|private/i.test(text) && /GitHub|username/i.test(text)
			? `<div class="t"><button class="btn btn-xs btn-default esc-login">${__("Enter Repository Login")}</button></div>`
			: "";
		return `<div class="esc-fix"><h6>${__("Suggested fix")}</h6>${blocks.join("")}${login}</div>`;
	}

	render_run(run) {
		if (!run) return;
		const running = ["Queued", "Running"].includes(run.status);
		const box = this.body.find(".esc-run");
		const stick = (() => {
			const pre = box.find(".esc-output")[0];
			return !pre || pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
		})();
		box.html(`
			<div class="esc-card">
				<h5>
					<span>${__("Update")} <a href="/app/es-central-update-log/${encodeURIComponent(run.name)}">${this.esc(run.name)}</a> ${this.pill(run.status)}</span>
					<span class="esc-muted" style="font-weight:400;font-size:12px">${this.esc(running ? run.current_step || "" : "")}</span>
				</h5>
				${run.error ? `<div class="text-danger" style="padding:10px 14px;white-space:pre-wrap">${this.esc(run.error)}</div>` : ""}
				${this.fix_html(run.suggested_fix)}
				${!running && run.summary ? `<div style="padding:10px 14px;white-space:pre-wrap">${this.esc(run.summary)}</div>` : ""}
				<pre class="esc-output">${this.esc(run.output || __("Starting..."))}</pre>
			</div>`);
		const pre = box.find(".esc-output")[0];
		if (pre && (running || stick)) pre.scrollTop = pre.scrollHeight;
	}
}
