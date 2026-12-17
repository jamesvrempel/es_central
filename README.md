# ES Central

A central console for the ES ERP applications on a bench.

It reads `frappe-bench/sites` and `frappe-bench/apps`, shows which application
is installed on which site, checks GitHub for newer commits, and updates the
applications, either when you press a button or on a schedule.

It is a separate Frappe app. Install it on one site per bench (more is fine).

## What it does

- **Applications**: every app in `sites/apps.txt`, with its version, branch,
  commit, the newest commit on GitHub, and the sites that use it.
- **Sites**: every folder in `sites/` that has a `site_config.json`, with the
  apps installed on it (asked from the site itself, as `bench list-apps` does).
- **Updates**: for the apps you choose, or for all that have something new.
  Each app has an update mode:
  - **Manual**: updated only when you press Update.
  - **Automatic**: updated on the schedule in ES Central Settings (daily,
    weekly or hourly), and only when GitHub has a newer commit.
- **Update log**: one record per run with the full output.

Only apps cloned from the GitHub account in the settings (`jamesvrempel` by
default) are managed. `frappe` and other apps are listed but left alone,
unless you change *Manage* to *All apps on the bench*.

## Install

```bash
cd ~/frappe-bench
bench get-app https://github.com/jamesvrempel/es_central
bench --site <site> install-app es_central
bench restart
```

Open **ES Central** from the apps screen, or go to `/app/es-central-console`.
The first visit reads the bench and checks GitHub.

## Set up

Open **ES Central Settings**.

1. **GitHub token.** The repositories are private, so the server needs a login
   to read them. Create a fine-grained personal access token on GitHub with
   read-only access to *Contents* for the repositories, and paste it here. It
   is stored encrypted. It is passed to git through the environment of that
   one command, so it is never in a command line, in the repository's config
   or in a log.

   **Username and password.** As an alternative, enter a username and
   password, and the host they are for (`github.com` by default). They are
   sent only to that host, over https, in the same way as the token. GitHub
   itself does not accept an account password for git, so for GitHub put a
   personal access token in the password field. Other hosts (GitLab, Gitea,
   Bitbucket) take a password or app password. If both a token and a
   username and password fit a repository, the username and password are used.

   **Login prompt.** The same username and password can be entered from the
   console: menu > *Repository Login*, or the link shown when a check or an
   update is refused. It asks once, saves the login in ES Central Settings
   and checks the repositories again.

   A token is not needed if the server can already fetch without a prompt
   (an SSH remote with a deploy key, or a credential helper).

2. **Restart.** An update ends with `bench restart`. That must work for the
   bench user without a password prompt. Test it in a terminal:

   ```bash
   cd ~/frappe-bench && bench restart
   ```

   If it asks for a password, run `sudo $(which bench) setup sudoers $(whoami)` once.
   (`$(which bench)` is needed when bench is installed under the bench user's
   home folder, where `sudo` does not look.)
   You can also enter another command, for example
   `sudo supervisorctl restart all`.

3. **Automatic updates.** Turn on *Update automatically*, choose when, then
   set the apps you want to *Automatic* in the console.

   If several sites on the bench have ES Central installed, only the site
   named in *Start automatic updates from this site* starts them. A lock on
   the bench stops two updates running at once in any case.

## What an update does

For the chosen apps, in this order:

1. `git fetch` and move to the newest commit of the app's branch. An app is
   skipped and reported, not overwritten, when
   - files were edited on the server and not committed (unless *Discard local
     changes* is on). `yarn.lock` and `package-lock.json` do not count: a
     package install rewrites them, so they are put back and the update goes on,
   - it has commits that are not on GitHub,
   - it is pinned to a tag or commit.
2. `bench setup requirements <apps>`
3. `bench build --app <app>` for each updated app that has assets
4. For each site that uses an updated app: `bench backup`, then
   `bench migrate`. A site whose backup fails is not migrated.
5. `bench restart`

If no app changed, steps 2 to 5 are skipped. Each step can be turned off in
the settings.

The update runs as its own process, not inside a web or background worker,
because the restart at the end stops those. Its output is written to
`frappe-bench/logs/es_central/<log name>.log` and copied to the log record.

## When an update fails

Each failure in a run comes with a suggested fix, shown in the console under
the error, in the log record (*Suggested fix*) and in the failure email. It
names the cause and the commands to try, filled in with the app, site and
bench path of that run. For example, a failed migrate lists the commands to
return each app to the commit it was on before the update. Commands are for a
terminal on the server, run as the bench user. ES Central does not run them
itself.

## Undoing an update

ES Central does not roll back by itself. The log shows the commit each app
was on before (`Updated 1a2b3c4d -> 5e6f7a8b`). To go back:

```bash
cd ~/frappe-bench/apps/<app>
git reset --hard <old commit>
cd ~/frappe-bench && bench --site <site> migrate && bench restart
```

If a migration already changed the database in a way the old code does not
accept, restore the backup that was taken before the migrate
(`sites/<site>/private/backups`).

## Notes

- **Who can use it.** System Managers only. The app runs git and bench
  commands on the server, with fixed commands and app names checked against
  the bench. The restart command in the settings is run as typed, so treat
  access to ES Central Settings like shell access for the bench user.
- **Shallow clones.** `bench get-app` makes a one-commit clone. For those,
  ES Central fetches one commit and resets to it, as `bench update` does.
- **systemd.** If the bench processes are managed by systemd rather than
  supervisor, the restart may also end the update process. The result up to
  that point is stored first, and the log is closed with that result.
- **node not found during a build.** A worker started by supervisor has a
  short PATH. ES Central adds `~/.local/bin` and the newest node under
  `~/.nvm`. If yours is elsewhere, add the folder in *Extra folders for PATH*.

## Files

| File | What it holds |
| --- | --- |
| `es_central/bench_ops.py` | Reads the bench and runs git. No frappe import. |
| `es_central/updater.py` | The update steps and the schedule arithmetic. No frappe import. |
| `es_central/suggestions.py` | The suggested fix for each kind of failure. No frappe import. |
| `es_central/runner.py` | Starts an update as its own process, keeps its record, scheduler entry points. |
| `es_central/scan.py` | Keeps the App and Site records in step with the bench. |
| `es_central/api.py` | What the console calls. |
| `es_central/es_central/page/es_central_console` | The console page. |

## License

MIT
