"""Reads the bench on disk and runs git against its apps.

Nothing in this file imports frappe, so it can be tested on its own and used
by the update runner while the site's code is being replaced underneath it.
"""

import base64
import datetime
import glob
import json
import os
import re
import shutil
import subprocess

APP_NAME = re.compile(r"^[A-Za-z0-9_]+$")
SITE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
BRANCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
VERSION_LINE = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']""", re.MULTILINE)
SKIP_SITE_DIRS = {"assets", "common_site_config.json", "apps.txt", "apps.json"}

GIT_TIMEOUT = 180
LIST_APPS_TIMEOUT = 120


class OpsError(Exception):
	"""Something about the bench or a repository stops the step. The text is shown to the user.

	`code` names the kind of problem, so that a fix can be suggested for it.
	"""

	def __init__(self, message, code="other"):
		super().__init__(message)
		self.code = code


# ---------------------------------------------------------------- paths


def sites_dir(bench):
	return os.path.join(bench, "sites")


def app_dir(bench, app):
	if not APP_NAME.match(app or ""):
		raise OpsError(f"'{app}' is not a valid app name.")
	return os.path.join(bench, "apps", app)


def bench_python(bench):
	candidate = os.path.join(bench, "env", "bin", "python")
	return candidate if os.path.exists(candidate) else shutil.which("python3") or "python3"


def find_bench_command(bench, configured=None):
	"""Path of the bench command line tool, or None when it cannot be found."""
	if configured:
		configured = os.path.expanduser(configured.strip())
		return configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else None
	found = shutil.which("bench", path=command_path(bench))
	return found


def command_path(bench, extra=None):
	"""PATH for commands started from a web worker.

	A worker started by supervisor has a short PATH. bench is usually in
	~/.local/bin, and node may live under ~/.nvm, so add those.
	"""
	home = os.path.expanduser("~")
	parts = []
	if extra:
		parts += [os.path.expanduser(p.strip()) for p in extra.split(":") if p.strip()]
	parts.append(os.path.join(bench, "env", "bin"))
	parts.append(os.path.join(home, ".local", "bin"))
	node_dirs = sorted(glob.glob(os.path.join(home, ".nvm", "versions", "node", "*", "bin")), key=_version_key)
	if node_dirs:
		parts.append(node_dirs[-1])
	parts += ["/usr/local/bin", "/usr/bin", "/bin"]
	parts += [p for p in os.environ.get("PATH", "").split(":") if p]
	seen, ordered = set(), []
	for part in parts:
		if part not in seen:
			seen.add(part)
			ordered.append(part)
	return ":".join(ordered)


def _version_key(path):
	numbers = re.findall(r"\d+", os.path.basename(os.path.dirname(path)))
	return [int(n) for n in numbers]


def command_env(bench, extra_path=None):
	env = dict(os.environ)
	env["PATH"] = command_path(bench, extra_path)
	# Never wait at a prompt for a username or password: fail instead.
	env["GIT_TERMINAL_PROMPT"] = "0"
	env["GIT_ASKPASS"] = "true"
	env.setdefault("LC_ALL", "C.UTF-8")
	return env


# ---------------------------------------------------------------- what is on the bench


def list_bench_apps(bench):
	"""Apps on the bench, in the order of sites/apps.txt."""
	names = []
	apps_txt = os.path.join(sites_dir(bench), "apps.txt")
	if os.path.exists(apps_txt):
		with open(apps_txt, encoding="utf-8") as handle:
			names = [line.strip() for line in handle if line.strip() and not line.startswith("#")]
	apps_root = os.path.join(bench, "apps")
	if not names and os.path.isdir(apps_root):
		names = sorted(os.listdir(apps_root))
	return [n for n in names if APP_NAME.match(n) and os.path.isdir(os.path.join(apps_root, n))]


def list_sites(bench):
	"""Every folder in sites/ that holds a site_config.json."""
	root = sites_dir(bench)
	sites = []
	if not os.path.isdir(root):
		return sites
	for entry in sorted(os.listdir(root)):
		if entry in SKIP_SITE_DIRS or not SITE_NAME.match(entry):
			continue
		if os.path.isfile(os.path.join(root, entry, "site_config.json")):
			sites.append(entry)
	return sites


def read_version(bench, app):
	"""The app's __version__, read from the file so that nothing is imported."""
	for path in (
		os.path.join(app_dir(bench, app), app, "__init__.py"),
		*sorted(glob.glob(os.path.join(app_dir(bench, app), "*", "__init__.py"))),
	):
		try:
			with open(path, encoding="utf-8") as handle:
				match = VERSION_LINE.search(handle.read())
		except OSError:
			continue
		if match:
			return match.group(1)
	return ""


def read_title(bench, app):
	path = os.path.join(app_dir(bench, app), app, "hooks.py")
	try:
		with open(path, encoding="utf-8") as handle:
			match = re.search(r"""^app_title\s*=\s*["']([^"']+)["']""", handle.read(), re.MULTILINE)
	except OSError:
		return ""
	return match.group(1) if match else ""


def site_apps(bench, site, env=None):
	"""Apps installed on a site, asked from the site itself.

	Returns (apps, error). The command is the one `bench --site X list-apps`
	runs, started directly so it does not depend on finding the bench tool.
	"""
	if not SITE_NAME.match(site or ""):
		return [], f"'{site}' is not a valid site name."
	base = [bench_python(bench), "-m", "frappe.utils.bench_helper", "frappe", "--site", site, "list-apps"]
	env = env or command_env(bench)
	try:
		result = subprocess.run(
			[*base, "--format", "json"],
			cwd=sites_dir(bench),
			env=env,
			capture_output=True,
			text=True,
			timeout=LIST_APPS_TIMEOUT,
			stdin=subprocess.DEVNULL,
			check=False,
		)
	except subprocess.TimeoutExpired:
		return [], "No answer from the site after two minutes."
	except OSError as exc:
		return [], str(exc)

	apps = _apps_from_json(result.stdout, site)
	if apps is not None:
		return apps, ""

	# An older version without --format: read the plain listing.
	try:
		result = subprocess.run(
			base,
			cwd=sites_dir(bench),
			env=env,
			capture_output=True,
			text=True,
			timeout=LIST_APPS_TIMEOUT,
			stdin=subprocess.DEVNULL,
			check=False,
		)
	except (subprocess.TimeoutExpired, OSError) as exc:
		return [], str(exc)
	if result.returncode != 0:
		return [], _last_lines(result.stderr or result.stdout, 3) or f"list-apps ended with code {result.returncode}."
	known = set(list_bench_apps(bench))
	apps = []
	for line in result.stdout.splitlines():
		token = line.split()[0] if line.split() else ""
		if token in known and token not in apps:
			apps.append(token)
	return apps, "" if apps else "The site did not list any apps."


def _apps_from_json(text, site):
	start = (text or "").rfind("{")
	while start != -1:
		try:
			data = json.loads(text[start:])
		except ValueError:
			start = text.rfind("{", 0, start)
			continue
		if isinstance(data, dict) and isinstance(data.get(site), list):
			return [str(a) for a in data[site]]
		return None
	return None


def _last_lines(text, count):
	lines = [line for line in (text or "").strip().splitlines() if line.strip()]
	return "\n".join(lines[-count:])


# ---------------------------------------------------------------- git


def git(directory, *args, env=None, timeout=GIT_TIMEOUT):
	return subprocess.run(
		["git", *args],
		cwd=directory,
		env=env,
		capture_output=True,
		text=True,
		timeout=timeout,
		stdin=subprocess.DEVNULL,
		check=False,
	)


def git_value(directory, *args, env=None):
	result = git(directory, *args, env=env)
	return result.stdout.strip() if result.returncode == 0 else ""


def parse_remote(url):
	"""(host, owner, repo) of a git remote address, or empty strings."""
	url = (url or "").strip()
	match = re.match(r"^(?:https?|ssh|git)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
	if not match:
		match = re.match(r"^(?:[^@/]+@)?([^/:]+):([^/]+)/([^/]+?)(?:\.git)?/?$", url)
	if not match:
		return "", "", ""
	return match.group(1).lower(), match.group(2), match.group(3)


def clean_url(url):
	"""The address without any username, password or token in it."""
	return re.sub(r"^(https?://)[^@/]+@", r"\1", (url or "").strip())


def has_credentials(url):
	return bool(re.match(r"^https?://[^@/]+@", (url or "").strip()))


def browse_url(url):
	host, owner, repo = parse_remote(url)
	return f"https://{host}/{owner}/{repo}" if host and owner and repo else ""


HOST_NAME = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")


def login_details(login):
	"""The login from the settings in one shape.

	`login` is a GitHub token as text, or a dict with any of: token, username,
	password, host (the host the username and password are for).
	"""
	if isinstance(login, dict):
		details = {key: str(login.get(key) or "").strip() for key in ("token", "username", "host")}
		# A password may start or end with a space, so it is kept as typed.
		details["password"] = str(login.get("password") or "")
	else:
		details = {"token": str(login or "").strip(), "username": "", "password": "", "host": ""}
	details["host"] = (details["host"] or "github.com").lower()
	return details


def has_login(login):
	details = login_details(login)
	return bool(details["token"] or (details["username"] and details["password"]))


def auth_env(env, url, login):
	"""Add the login from the settings to one git command through its environment.

	The login never appears in a command line, in the repository's config or
	in the log. It is only sent over https, only when the remote address does
	not already carry its own login, and only to the host it is meant for: a
	username and password go to the host named beside them, a GitHub token
	goes to github.com. When both fit, the username and password are used.
	"""
	env = dict(env or os.environ)
	details = login_details(login)
	host = parse_remote(url)[0]
	if not host or not HOST_NAME.match(host) or not re.match(r"^https://", url or "") or has_credentials(url):
		return env
	if details["username"] and details["password"] and host == details["host"]:
		pair = f"{details['username']}:{details['password']}"
	elif details["token"] and host == "github.com":
		pair = f"x-access-token:{details['token']}"
	else:
		return env
	basic = base64.b64encode(pair.encode()).decode()
	count = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
	env[f"GIT_CONFIG_KEY_{count}"] = f"http.https://{host}/.extraheader"
	env[f"GIT_CONFIG_VALUE_{count}"] = f"AUTHORIZATION: basic {basic}"
	env["GIT_CONFIG_COUNT"] = str(count + 1)
	return env


def git_with_login(directory, args, env, url, login, timeout=GIT_TIMEOUT):
	"""Run a git command that talks to the remote, with the saved login.

	If the remote refuses the saved login, the command is tried once more
	without it. A wrong or expired login then cannot break a repository that
	needs none (a public one, or one the server can already reach by itself).
	"""
	with_login = auth_env(env, url, login)
	result = git(directory, *args, env=with_login, timeout=timeout)
	sent_login = with_login.get("GIT_CONFIG_COUNT") != dict(env).get("GIT_CONFIG_COUNT")
	if result.returncode != 0 and sent_login and git_error_code(result.stderr) == "auth":
		retry = git(directory, *args, env=env, timeout=timeout)
		if retry.returncode == 0:
			return retry
	return result


def pick_remote(directory, branch=None, env=None):
	"""bench names the remote 'upstream'; a plain clone has 'origin'."""
	remotes = git_value(directory, "remote", env=env).split()
	if not remotes:
		return ""
	if branch:
		tracked = git_value(directory, "config", "--get", f"branch.{branch}.remote", env=env)
		if tracked in remotes:
			return tracked
	for name in ("upstream", "origin"):
		if name in remotes:
			return name
	return remotes[0]


def app_info(bench, app, env=None):
	"""Everything that can be read about an app without touching the network."""
	directory = app_dir(bench, app)
	env = env or command_env(bench)
	info = {
		"app": app,
		"title": read_title(bench, app),
		"version": read_version(bench, app),
		"is_git": False,
		"branch": "",
		"detached": False,
		"commit": "",
		"commit_date": None,
		"commit_message": "",
		"remote": "",
		"remote_url": "",
		"repository": "",
		"host": "",
		"owner": "",
		"repo": "",
		"shallow": False,
		"local_changes": False,
	}
	if not os.path.exists(os.path.join(directory, ".git")):
		return info
	top = git_value(directory, "rev-parse", "--show-toplevel", env=env)
	if not top or os.path.realpath(top) != os.path.realpath(directory):
		return info

	info["is_git"] = True
	branch = git_value(directory, "rev-parse", "--abbrev-ref", "HEAD", env=env)
	info["detached"] = branch in ("", "HEAD")
	info["branch"] = "" if info["detached"] else branch
	info["commit"] = git_value(directory, "rev-parse", "HEAD", env=env)
	stamp = git_value(directory, "log", "-1", "--format=%ct", env=env)
	if stamp.isdigit():
		info["commit_date"] = datetime.datetime.fromtimestamp(int(stamp))
	info["commit_message"] = git_value(directory, "log", "-1", "--format=%s", env=env)[:140]
	info["remote"] = pick_remote(directory, info["branch"], env=env)
	if info["remote"]:
		# The address as written in the config, before any url rewriting.
		info["remote_url"] = git_value(directory, "config", "--get", f"remote.{info['remote']}.url", env=env)
		info["repository"] = clean_url(info["remote_url"])
		info["host"], info["owner"], info["repo"] = parse_remote(info["remote_url"])
	info["shallow"] = git_value(directory, "rev-parse", "--is-shallow-repository", env=env) == "true"
	info["local_changes"] = bool(local_changes(directory, env=env)[0])
	return info


def remote_head(bench, info, token=None, env=None):
	"""The newest commit of the app's branch on its remote."""
	if not info.get("is_git"):
		raise OpsError("Not a git repository.", "not_git")
	if info.get("detached") or not info.get("branch"):
		raise OpsError("Not on a branch, so there is nothing to follow.", "pinned")
	if not info.get("remote"):
		raise OpsError("The repository has no remote.", "no_remote")
	if not BRANCH_NAME.match(info["branch"]):
		raise OpsError(f"Branch name '{info['branch']}' is not usable.")
	env = env or command_env(bench)
	ref = f"refs/heads/{info['branch']}"
	try:
		result = git_with_login(
			app_dir(bench, info["app"]),
			["ls-remote", "--heads", info["remote"], ref],
			env,
			info.get("remote_url"),
			token,
			timeout=60,
		)
	except subprocess.TimeoutExpired as exc:
		raise OpsError("No answer from the remote after 60 seconds.", "network") from exc
	if result.returncode != 0:
		raise OpsError(explain_git_error(result.stderr), git_error_code(result.stderr))
	for line in result.stdout.splitlines():
		parts = line.split()
		if len(parts) == 2 and parts[1] == ref:
			return parts[0]
	raise OpsError(f"Branch '{info['branch']}' was not found on the remote.", "branch_missing")


def git_error_code(stderr):
	lowered = (stderr or "").lower()
	if (
		"could not read username" in lowered
		or "authentication failed" in lowered
		or "terminal prompts disabled" in lowered
		or "invalid username or token" in lowered
		or "password authentication is not supported" in lowered
	):
		return "auth"
	if "repository not found" in lowered:
		return "auth"
	if "permission denied (publickey)" in lowered:
		return "ssh_key"
	if "could not resolve host" in lowered or "failed to connect" in lowered or "connection timed out" in lowered:
		return "network"
	if "couldn't find remote ref" in lowered:
		return "branch_missing"
	return "git"


def explain_git_error(stderr):
	text = _last_lines(stderr, 3)
	lowered = text.lower()
	if "could not read username" in lowered or "authentication failed" in lowered or "terminal prompts disabled" in lowered:
		return "The remote did not accept the login. For a private repository, add a GitHub token, or a username and password, in ES Central Settings."
	if "repository not found" in lowered:
		return "Repository not found. If it is private, the login in ES Central Settings needs read access to it."
	if "permission denied (publickey)" in lowered:
		return "The SSH key of the bench user was not accepted by the remote."
	if "could not resolve host" in lowered:
		return "The server could not reach the remote (name lookup failed)."
	if "couldn't find remote ref" in lowered:
		return "The branch was not found on the remote."
	return text or "git ended with an error."


# Files a package install rewrites by itself. A change to one of these is not
# somebody's edit, so it never blocks an update: the file is put back first.
GENERATED_FILES = {"yarn.lock", "package-lock.json", "pnpm-lock.yaml"}


def local_changes(directory, env=None):
	"""Tracked files changed on the server and not committed, as (edits, generated).

	`edits` are status lines ("M path") for files a person changed.
	`generated` are paths of lock files that an install rewrote.
	"""
	result = git(directory, "status", "--porcelain", "--untracked-files=no", env=env)
	edits, generated = [], []
	if result.returncode != 0:
		return edits, generated
	for line in result.stdout.splitlines():
		if len(line) < 4:
			continue
		status, path = line[:2], line[3:].strip().strip('"')
		if status.strip() == "M" and os.path.basename(path) in GENERATED_FILES:
			generated.append(path)
		else:
			edits.append(f"{status.strip()} {path}")
	return edits, generated


def pull_app(bench, info, token=None, env=None, discard_local_changes=False, log=None):
	"""Bring one app to the newest commit of its branch.

	Returns (old_commit, new_commit); they are equal when nothing changed.
	"""
	directory = app_dir(bench, info["app"])
	env = env or command_env(bench)
	if not info.get("is_git"):
		raise OpsError("Not a git repository.", "not_git")
	if info.get("detached") or not info.get("branch"):
		raise OpsError("Not on a branch (pinned to a tag or commit). Left as it is.", "pinned")
	if not info.get("remote"):
		raise OpsError("The repository has no remote.", "no_remote")
	if not BRANCH_NAME.match(info["branch"]):
		raise OpsError(f"Branch name '{info['branch']}' is not usable.")

	def say(text):
		if log:
			log(text)

	old = git_value(directory, "rev-parse", "HEAD", env=env)
	edits, generated = local_changes(directory, env=env)
	if generated:
		# Rewritten by yarn or npm during an install, not edited by a person.
		say("$ git checkout -- " + " ".join(generated))
		result = git(directory, "checkout", "--", *generated, env=env)
		if result.returncode == 0:
			say("Put back " + ", ".join(generated) + " (rewritten by a package install, not a hand edit).")
		else:
			edits += [f"M {path}" for path in generated]
	dirty = "\n".join(edits)
	if dirty and not discard_local_changes:
		raise OpsError(
			"Files in the app folder were changed on the server and not committed:\n"
			+ "\n".join(dirty.splitlines()[:10])
			+ "\nCommit or undo them, or turn on 'Discard local changes' in the settings.",
			"local_changes",
		)

	shallow = git_value(directory, "rev-parse", "--is-shallow-repository", env=env) == "true"
	fetch = ["fetch", "--no-tags", *(["--depth", "1"] if shallow else []), info["remote"], info["branch"]]
	say("$ git " + " ".join(fetch))
	try:
		result = git_with_login(directory, fetch, env, info.get("remote_url"), token, timeout=600)
	except subprocess.TimeoutExpired as exc:
		raise OpsError("git fetch did not finish in ten minutes.", "network") from exc
	if result.returncode != 0:
		say(_last_lines(result.stderr, 6))
		raise OpsError(explain_git_error(result.stderr), git_error_code(result.stderr))

	target = git_value(directory, "rev-parse", "FETCH_HEAD", env=env)
	if not target:
		raise OpsError("The fetch finished, but the new commit could not be read.")
	if target == old:
		return old, old

	if shallow or (dirty and discard_local_changes):
		# A shallow copy holds one commit, so there is no history to merge through.
		step = ["reset", "--hard", target]
	else:
		step = ["merge", "--ff-only", target]
	say("$ git " + " ".join(step))
	result = git(directory, *step, env=env, timeout=600)
	if result.returncode != 0:
		say(_last_lines(result.stderr or result.stdout, 6))
		if step[0] == "merge":
			raise OpsError(
				"The app has commits on this server that are not on the remote, so it cannot be moved forward. "
				"Push or remove those commits first.",
				"diverged",
			)
		raise OpsError(_last_lines(result.stderr, 3) or "git reset failed.")
	return old, git_value(directory, "rev-parse", "HEAD", env=env)
