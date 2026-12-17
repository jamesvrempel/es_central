"""What to try when a step of an update fails.

Each kind of failure has a code (see OpsError.code and Updater.fail). This
file turns a code and its details into a short suggestion. Lines that start
with "$ " are commands for a terminal on the server, run as the bench user.
No frappe import.
"""


def suggest(code, ctx=None):
	"""A suggested fix for one failure, or "" when there is nothing useful to say."""
	ctx = dict(ctx or {})
	builder = _BUILDERS.get(code) or _other
	lines = builder(_Details(ctx))
	return "\n".join(line for line in lines if line is not None)


class _Details:
	def __init__(self, ctx):
		self.app = ctx.get("app") or "<app>"
		self.site = ctx.get("site") or "<site>"
		self.bench = ctx.get("bench") or "~/frappe-bench"
		self.branch = ctx.get("branch") or "<branch>"
		self.remote = ctx.get("remote") or "upstream"
		self.repo = ctx.get("repo") or ""
		self.repository = ctx.get("repository") or ""
		self.has_token = bool(ctx.get("has_token"))
		self.uses_password = bool(ctx.get("uses_password"))
		self.uses_ssh = bool(ctx.get("uses_ssh"))
		self.has_bench_command = bool(ctx.get("has_bench_command"))
		self.restart_command = ctx.get("restart_command") or "bench restart"
		# [(app, commit before the update)] for the apps this run moved forward.
		self.updated = ctx.get("updated") or []
		self.app_dir = f"{self.bench}/apps/{self.app}"


def _auth(d):
	where = d.repo or "this repository"
	if d.uses_ssh:
		return _ssh_key(d)
	if d.has_token and d.uses_password:
		return [
			f"The username and password in ES Central Settings were not accepted for {where}.",
			"On GitHub, the account password does not work for git: enter a personal access token in the password field "
			"(or use the GitHub token field and leave the username empty).",
			"On other hosts, check the username, that the password or app password is current, that 'Login is for host' "
			"matches the host in the repository address, and that the account can read this repository.",
			"Save the settings, then press Update again.",
		]
	if d.has_token:
		return [
			f"The GitHub token in ES Central Settings was not accepted for {where}.",
			"Check on GitHub (Settings > Developer settings > Personal access tokens) that the token has not expired, "
			f"that its repository access includes {where}, and that it has read access to Contents.",
			"Paste the new or corrected token into ES Central Settings > GitHub token, save, then press Update again.",
		]
	return [
		f"{where} is private and no login is set." if d.repo else "The repository is private and no login is set.",
		"Create a fine-grained personal access token on GitHub with read-only access to Contents for this repository, "
		"paste it into ES Central Settings > GitHub token, save, then press Update again.",
		"For a host other than GitHub, enter a username and password in ES Central Settings instead.",
	]


def _ssh_key(d):
	return [
		"This app is cloned over SSH, and GitHub did not accept the bench user's key.",
		"Test the key from the server:",
		"$ ssh -T git@github.com",
		"If that is refused, add the bench user's public key to the repository as a deploy key, "
		"or switch the app to https so that the login in ES Central Settings is used:",
		f"$ cd {d.app_dir} && git remote set-url {d.remote} https://github.com/{d.repo or '<account>/<repo>'}.git",
	]


def _network(d):
	return [
		"The server could not reach the remote. Check its internet connection and DNS:",
		"$ curl -sI https://github.com | head -1",
		"If that works, press Update again. GitHub may have been briefly unavailable.",
	]


def _branch_missing(d):
	return [
		f"Branch '{d.branch}' no longer exists on the remote. It may have been merged and deleted.",
		"See which branches exist, then switch the app to one of them:",
		f"$ cd {d.app_dir} && git ls-remote --heads {d.remote}",
		f"$ cd {d.bench} && bench switch-to-branch <branch> {d.app}",
	]


def _local_changes(d):
	return [
		"Files of this app were edited on the server. See what changed:",
		f"$ cd {d.app_dir} && git status && git diff",
		"To keep the edits, commit and push them from the server, or set them aside:",
		f"$ cd {d.app_dir} && git stash",
		"To throw them away, turn on 'Discard local changes' in ES Central Settings, or run:",
		f"$ cd {d.app_dir} && git checkout -- .",
		"Then press Update again.",
	]


def _diverged(d):
	return [
		"This app has commits that exist only on this server. See them:",
		f"$ cd {d.app_dir} && git log --oneline FETCH_HEAD..HEAD",
		"To keep them, push them to GitHub first:",
		f"$ cd {d.app_dir} && git push {d.remote} HEAD:{d.branch}",
		"To drop them and take the GitHub version (they are lost):",
		f"$ cd {d.app_dir} && git reset --hard FETCH_HEAD",
		"Then press Update again.",
	]


def _pinned(d):
	return [
		"This app is checked out at a fixed tag or commit, not a branch, so there is nothing to follow.",
		"To have it follow a branch:",
		f"$ cd {d.bench} && bench switch-to-branch <branch> {d.app}",
	]


def _not_git(d):
	return [
		"The app folder is not a git clone, so it cannot be updated from GitHub.",
		"Replace it with a clone. Move the folder aside first, in case it holds changes:",
		f"$ cd {d.bench} && mv apps/{d.app} ~/{d.app}.old && bench get-app <repository address>",
	]


def _no_remote(d):
	return [
		"The app's repository has no remote to fetch from. Add one:",
		f"$ cd {d.app_dir} && git remote add upstream https://github.com/<account>/{d.app}.git",
	]


def _git(d):
	return [
		"Run the fetch by hand to see git's full message:",
		f"$ cd {d.app_dir} && git fetch {d.remote} {d.branch}",
		"If the repository looks damaged, check it:",
		f"$ cd {d.app_dir} && git status && git fsck",
	]


def _requirements(d):
	return [
		"Installing the Python or node packages failed. The output above shows which package.",
		"Run it by hand to see the whole error:",
		f"$ cd {d.bench} && bench setup requirements {d.app if d.app != '<app>' else ''}".rstrip(),
		"A common cause is a package that needs a newer Python or node than the server has, or no internet access to PyPI or npm.",
		"The new code is already in place, so once this passes, press Update again or finish by hand: bench build, bench migrate, bench restart.",
	]


def _build(d):
	return [
		"Building the assets failed. Run it by hand to see the whole error:",
		f"$ cd {d.bench} && bench build --app {d.app}",
		"If it says node or yarn was not found, find where node is and add that folder to "
		"ES Central Settings > Advanced > Extra folders for PATH:",
		"$ dirname $(which node)",
		"If it ran out of memory, close other work on the server or add swap, then build again.",
	]


def _backup(d):
	return [
		"The backup failed, so the site was left unmigrated on purpose. Check the disk space first:",
		f"$ df -h {d.bench}/sites",
		"Then run the backup by hand to see the error:",
		f"$ cd {d.bench} && bench --site {d.site} backup",
		f"When it works, finish the update of this site: bench --site {d.site} migrate, then bench restart.",
	]


def _migrate(d):
	lines = [
		"The migrate failed. The site now runs new code with a database that is only partly updated, so deal with this before users return.",
		"Run it by hand to see the full error:",
		f"$ cd {d.bench} && bench --site {d.site} migrate",
		"If it is a bug in the new version, fix it on GitHub and press Update again.",
	]
	if d.updated:
		lines.append("To go back to the code from before this update:")
		for app, old in d.updated:
			lines.append(f"$ cd {d.bench}/apps/{app} && git reset --hard {old[:12]}")
		lines.append(f"$ cd {d.bench} && bench --site {d.site} migrate && {d.restart_command}")
	lines.append(
		f"If the old code no longer accepts the database, restore the backup taken just before the migrate "
		f"(newest file in sites/{d.site}/private/backups):"
	)
	lines.append(f"$ cd {d.bench} && bench --site {d.site} restore <backup file>")
	return lines


def _restart(d):
	return [
		"The new code is in place, but the running processes still use the old code until the bench restarts.",
		"Run the restart in a terminal:",
		f"$ cd {d.bench} && {d.restart_command}",
		"If it asks for a password, allow the bench user to restart without one, once:",
		"$ sudo $(which bench) setup sudoers $(whoami)",
		"If the bench is started with 'bench start' (a development setup), stop and start it yourself, "
		"and turn off 'Restart the bench afterwards' in ES Central Settings.",
	]


def _no_bench_command(d):
	return [
		"ES Central could not find the bench command, which it needs for the restart.",
		"Find it in a terminal as the bench user:",
		"$ which bench",
		"Enter that path in ES Central Settings > Advanced > Path of the bench command. Then restart once by hand:",
		f"$ cd {d.bench} && {d.restart_command}",
	]


def _restart_command(d):
	return [
		"The restart command in ES Central Settings could not be read. Check its quotes, or set it back to: bench restart",
		"Then restart once by hand, because the new code is already in place:",
		f"$ cd {d.bench} && bench restart",
	]


def _timeout(d):
	return [
		"The step took longer than allowed and was stopped.",
		"Raise 'Minutes one step may take' in ES Central Settings > Advanced, then press Update again.",
	]


def _unexpected(d):
	return [
		"The update stopped on an error ES Central did not expect. The traceback is at the end of the output.",
		"Check the state of the bench before trying again:",
		f"$ cd {d.bench} && bench version && bench --site all list-apps",
		"If the traceback points at ES Central itself, please report it with the output of this run.",
	]


def _other(d):
	return ["See the output of this run for the details, fix the cause, then press Update again."]


_BUILDERS = {
	"auth": _auth,
	"ssh_key": _ssh_key,
	"network": _network,
	"branch_missing": _branch_missing,
	"local_changes": _local_changes,
	"diverged": _diverged,
	"pinned": _pinned,
	"not_git": _not_git,
	"no_remote": _no_remote,
	"git": _git,
	"requirements": _requirements,
	"build": _build,
	"backup": _backup,
	"migrate": _migrate,
	"restart": _restart,
	"no_bench_command": _no_bench_command,
	"restart_command": _restart_command,
	"timeout": _timeout,
	"unexpected": _unexpected,
	"other": _other,
}


def heading(problem):
	"""A short label for a fix. The full problem is already in the Errors field.

	"hrms: The remote did not accept..." becomes "For hrms"; a problem that
	names no app or site keeps its first line.
	"""
	first = (problem or "").strip().splitlines()[0] if (problem or "").strip() else "Problem"
	subject, colon, _rest = first.partition(": ")
	if colon and subject and " " not in subject:
		return f"For {subject}"
	return first


def as_text(suggestions):
	"""All suggestions of a run as one block of text, for the log record and the email."""
	blocks = []
	for item in suggestions or []:
		if item.get("suggestion"):
			blocks.append(f"{heading(item.get('problem'))}\n{item['suggestion']}")
	return "\n\n".join(blocks)
