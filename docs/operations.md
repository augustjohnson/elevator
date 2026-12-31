# Operations

All commands run on the machine from `/opt/elevator` with sudo, including
`docker`: the owner's account isn't in the `docker` group, which would be
the same as root.

## Setup

```
sudo git clone https://github.com/augustjohnson/elevator.git /opt/elevator
sudo /opt/elevator/host/setup.sh
```

This installs Docker from the Ubuntu archive, generates `.env`, installs the
hourly cron job and starts Gitea at http://elevator.lan:3000.

Then set the machine to your time zone, so the midnight reboot happens at
your midnight (`timedatectl list-timezones` lists them):

```
sudo timedatectl set-timezone America/New_York
```

## Looking at things

| What | Command |
|---|---|
| Is everything up? | `docker compose ps` |
| Reconcile and update log | `journalctl -t elevator` |
| Gitea log | `journalctl -f CONTAINER_NAME=gitea` |
| App log | `journalctl -f CONTAINER_NAME=app` |
| Egress proxy log (every worker request) | `journalctl -f CONTAINER_NAME=squid` |
| Model proxy and Gitea front door log | `journalctl -f CONTAINER_NAME=caddy` |
| Gitea version | `docker exec gitea gitea --version` |
| Snapshots before updates | `ls -lh /srv/elevator/snapshots` |

## Updates

Everything moves to its newest version on its own:

- **Gitea:** `bin/elevator-reconcile` runs every hour at :23. It pulls the
  `latest-rootless` image, and if it's new, stops Gitea, snapshots
  `/srv/elevator/gitea` to `/srv/elevator/snapshots/` (the last 10 are kept),
  and starts the new version. A new version migrates the database on start
  and can't be rolled back except from a snapshot.
- **Ubuntu and Docker:** unattended-upgrades installs security and regular
  updates daily and reboots at midnight, local time, when one needs it.
- **This repo's config:** the same hourly run does `git pull --ff-only`, so a
  merged change reaches the machine within the hour. Run it now with
  `sudo bin/elevator-reconcile`.

If Gitea doesn't come back after an update, the log says `gitea isn't
healthy`. Restore the snapshot from just before:

```
docker compose stop gitea
mv /srv/elevator/gitea /srv/elevator/gitea.broken
tar -xzf /srv/elevator/snapshots/gitea-2026-12-30-1123.tar.gz -C /srv/elevator
```

Then, so the next run doesn't upgrade again straight away, change the image
in `compose.yaml` to the last good version (say `gitea/gitea:29.0.0-rootless`),
push, and run `sudo bin/elevator-reconcile`. Put `latest-rootless` back once
a fixed release is out.

## Workers

Worker VMs run under LXD, set up by `host/workers.sh` (setup runs it; re-run
it with `sudo host/workers.sh` after changing it):

- **Storage:** the `workers` pool, a 150 GB LVM thin pool in the disk space
  the installer left unused.
- **Network:** the `workers` bridge at 10.77.0.1/24, with no NAT, no IPv6
  and no outside DNS. Its rules (`workers-egress`) let a worker open
  connections only to 10.77.0.1 on 3000 (Gitea), 3128 (egress proxy), 8080
  (model proxy) and 8081 (the app's API). Everything else is rejected.
- **Profile:** `worker` gives each VM 2 CPUs, 3 GB of memory and a 30 GB disk
  on that network.

### Worker VMs

Every worker is a copy of `worker-base`, a stopped VM with the newest Claude
Code and Gitea runner in it. `bin/elevator-build-worker` builds it (as root or
anyone in the `lxd` group): this machine downloads both programs, checks them
against their publishers' SHA-256 sums and copies them in, so the VM needs no
network to build. Rebuild it to update them; `lxc config show worker-base`
shows the versions.

Inside, Claude Code sends no telemetry or error reports and doesn't update
itself, and Ubuntu's own updates are off: updates come from a rebuild.

Two workers run now, kept apart so the agent can't touch what judges its work:

- **`worker`** runs Claude Code. Granted `model`.
- **`checks`** runs the Gitea runner, with 2 GB of memory. Granted nothing
  beyond Gitea.

To make one: `lxc copy worker-base NAME && lxc start NAME`, add it to
`/srv/elevator/jobs.toml`, and run `sudo bin/elevator-grants`. For `checks`,
use `lxc copy worker-base checks -c limits.memory=2GiB`.

Register the runner in `checks` (the token goes straight from Gitea into the
VM):

```
sudo docker exec gitea gitea actions generate-runner-token | lxc exec checks --user 1000 --group 1000 --cwd /home/ubuntu/runner --env HOME=/home/ubuntu -- sh -c 'read -r t && gitea-runner config generate > config.yaml && GITEA_RUNNER_REGISTRATION_TOKEN="$t" gitea-runner register --no-interactive --config config.yaml --instance http://elevator.lan:3000 --name checks --labels elevator:host'
lxc exec checks -- systemctl start gitea-runner
```

It runs jobs directly in the VM with `runs-on: elevator`. JavaScript actions
(`uses: actions/...`) don't work yet: the runner would need Node.js, which it
can't download.

Give `worker` the Gitea worker account's token (asked for, not shown):

```
read -rsp "Worker's Gitea token: " t && echo && printf 'http://worker:%s@elevator.lan:3000\n' "$t" | lxc exec worker --user 1000 --group 1000 --env HOME=/home/ubuntu -- sh -c 'umask 077 && cat > ~/.git-credentials && git config --global credential.helper store && git config --global user.name worker && git config --global user.email worker@elevator.lan'; unset t
```

Run Claude Code in it as the `ubuntu` user:

```
lxc exec worker --user 1000 --group 1000 --cwd /home/ubuntu --env HOME=/home/ubuntu -- claude -p "..."
```

The worker opens pull requests with Gitea's AGit flow, which needs no API
token: `git push origin HEAD:refs/for/main -o topic=NAME -o title="..."`.

| What | Command |
|---|---|
| Running workers | `lxc list` |
| Shell in a worker | `lxc exec NAME -- bash` |
| The fence rules | `lxc network acl show workers-egress` |

## Tasks

`bin/elevator-task` starts a task: a live Claude Code session in `worker`, on
a fresh clone of one repo, on a branch named after the task. Its first
message is the goal and the house rules: work only in the clone, don't
change the checks, ask before adding a package, open a pull request with
AGit, and say what shows it works.

```
ssh -t elevator.lan /opt/elevator/bin/elevator-task august/scratch "Add a section about setup to the README"
```

- `--print` runs it without a session and prints the result. It may only use
  git and edit files, so anything else it wants is refused rather than asked.
- It runs as anyone in the `lxd` group, without sudo. The repo must be in the
  `default` organization, or have the worker account as a collaborator.
- Each task's clone is in `worker` at `/home/ubuntu/tasks/<task>`, and Claude
  Code keeps its transcript under `/home/ubuntu/.claude/`.
- Each start and finish is logged: `journalctl -t elevator-task`.

## Network grants

A worker reaches the outside world only through two proxies on 10.77.0.1,
and only what its job is granted:

- **Named grants** are in `network.toml` in this repo: each name lists the
  hosts it allows (`python-packages` is `pypi.org` and
  `files.pythonhosted.org`). Add or change names there.
- **Which job gets which names** is decided in the app, at
  http://elevator.lan/admin/core/job/: a job is a worker VM or container with
  the same name, and each of its grants names one of those, optionally until
  a time. `gitea` is always granted; a job that isn't listed gets nothing
  else. The app refuses a name that isn't in `network.toml`, and logs every
  grant given, changed or taken away under who did it.

The app writes the jobs to `/srv/elevator/app/jobs.json` whenever one
changes, and the `elevator-grants.path` unit runs `bin/elevator-grants` at
once to apply them (its log is in `journalctl -t elevator`). The hourly
reconcile runs it too, which is when expired grants end. The app never
changes the fence itself, and never sees a job's token. `bin/elevator-grants`
writes the rules for:

- **The egress proxy** (Squid, port 3128): the job's hosts and nothing else.
  Every request is logged with the job's name, allowed or refused.
- **The model proxy** (Caddy, port 8080): only jobs granted `model`. It swaps
  the job's token for `CLAUDE_CODE_OAUTH_TOKEN` from `.env` (the owner's
  Claude subscription, from `claude setup-token`), so that token never
  enters a worker.

Each job has one token, its login to both proxies and the app's API, kept in
`/srv/elevator/grants/tokens.json`. Removing a job revokes it. A running VM named after the job gets the token and proxy settings, for
`lxc exec` sessions and in `/etc/elevator/env` for services inside it.

Caddy also serves Gitea on port 3000, for the home network and workers. Gitea
itself listens on `127.0.0.1:3001` only.

Before the app had the jobs, they were in `/srv/elevator/jobs.toml`, which
`bin/elevator-grants` still reads while `jobs.json` doesn't exist. To move
them into the app, once:

```
sudo cat /srv/elevator/jobs.toml | sudo docker exec -i app python manage.py import_jobs
```

## The router's log

The OpenWrt router sends its log to this machine over syslog, UDP port 514.
rsyslog accepts it only from the default gateway, the router's own address,
and writes it to `/var/log/router/router.log`, not the system log.
It's rotated daily and kept 30 days. `bin/elevator-reconcile` installs the
rsyslog and logrotate settings from `host/rsyslog/` and `host/logrotate/`.

On the router, in LuCI: **System → System → Logging**, set **External system
log server** to this machine's address, port `514`, protocol UDP.

| What | Command |
|---|---|
| Watch it arrive | `tail -f /var/log/router/router.log` |
| Older days | `ls /var/log/router/` |

### Bandwidth per device

The router's firewall counts bytes per LAN address, and every 5 minutes
`bin/elevator-router-counters` reads the counters with a key the router lets
run nothing but its counter script. Readings go to
`/var/log/router/net/YYYY-MM-DD.jsonl`, kept 30 days. Setting up the router
side is in `router/README.md`. Its log line is in `journalctl -t elevator`.

The log isn't in the nightly backup. Agents never see it: it's mounted only
in `router-jobs`, read-only.

### router-jobs

`router-jobs` runs the `router-analysis` repo's workflows: a daily report at
06:15 UTC, and its tests on pull requests. It's an LXD container, not a VM,
since it runs only code the owner writes and merges, never an agent's. It's
on the workers network behind the same fence, with 512 MB of memory and
`/var/log/router` mounted read-only.

`bin/elevator-router-jobs` sets it up and moves its runner to the newest
release (as root or anyone in the `lxd` group). Then add it to
`/srv/elevator/jobs.toml` with no grants beyond Gitea, and register its
runner to `august/router-analysis` only, so no other repo's workflows run
next to the log:

```
printf '\n[router-jobs]\nnetwork = []\n' | sudo tee -a /srv/elevator/jobs.toml >/dev/null && sudo bin/elevator-grants
sudo docker exec gitea gitea actions generate-runner-token --scope august/router-analysis | lxc exec router-jobs --user 1000 --group 1000 --cwd /home/ubuntu/runner --env HOME=/home/ubuntu -- sh -c 'read -r t && gitea-runner config generate > config.yaml && GITEA_RUNNER_REGISTRATION_TOKEN="$t" gitea-runner register --no-interactive --config config.yaml --instance http://elevator.lan:3000 --name router-jobs --labels router:host'
lxc exec router-jobs -- systemctl start gitea-runner
```

Its workflows use `runs-on: router`. Keep `worker` off the repo's
collaborators.

## Backups

`bin/elevator-backup` runs nightly at 23:40 and archives what can't be
rebuilt from this repo: Gitea's data (repos, database, config), `.env`,
`jobs.toml` and the job tokens. Gitea stops for a few seconds while it does.
The worker VMs and proxy rules rebuild from the repo, so they aren't in it.

- **Here:** `/srv/elevator/backups/`, kept 7 days, each with a `.sha256`.
- **Off the machine:** copied to `BACKUP_TARGET` in `.env` with rsync over
  SSH, using root's key `/root/.ssh/elevator-backup`, and checked against
  the original. It never overwrites or deletes anything there, so the other
  machine's snapshots decide how long copies are kept.
- **Run one now:** `sudo bin/elevator-backup`. Its log line is in
  `journalctl -t elevator`.

The archive holds `.env`, so it contains Gitea's secret key and the Claude
token. Keep the backup folder readable by the backup account only.

### Restoring on a new machine

1. Install Ubuntu Server, clone this repo to `/opt/elevator` and run
   `sudo host/setup.sh` (it creates a fresh `.env` and an empty Gitea).
2. Stop Gitea and put the backup in place of the fresh files:

   ```
   cd /opt/elevator && sudo docker compose stop gitea
   sudo rm -rf /srv/elevator/gitea
   sudo tar -xzf elevator-2026-12-31-2340.tar.gz -C /
   sudo bin/elevator-reconcile
   ```

3. Run `sudo bin/elevator-build-worker`, copy the workers again (see Worker
   VMs), and run `sudo bin/elevator-grants`. Setup already made their network.

## The app

Django, at http://elevator.lan/ (design in `docs/app.md`). The hourly
reconcile builds it from `app/`, rebuilds it from scratch daily for the newest
Python and Django, snapshots its database before a new image, and checks it's
healthy afterwards. Its database is in the nightly backup.

Make the owner account once (it asks for a password):

```
sudo docker exec -it app python manage.py createsuperuser --username august
```

| What | Command |
|---|---|
| Its log | `journalctl -f CONTAINER_NAME=app` |
| Run its tests | `sudo docker exec app python manage.py test` |
| Reports from workflows | http://elevator.lan/reports/ |
| A Django shell | `sudo docker exec -it app python manage.py shell` |

If it isn't healthy after an update, restore its snapshot the same way as
Gitea's, with `app` in place of `gitea`.

### The API for workflows

Workflows report results to the app at `$ELEVATOR_API/reports`, on the
gateway's port 8081, which serves only `/api/`. They sign in with their job's
token, `$ELEVATOR_TOKEN`; both are in each worker's settings, from
`bin/elevator-grants`. The app has only SHA-256 hashes of the tokens, in
`/srv/elevator/app/job-tokens.json`, so it knows a job by its token but can't
use it. A token can report a result, never grant or answer anything.

```
curl -fsS -H "Authorization: Bearer $ELEVATOR_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "router-daily", "day": "2026-12-30", "body": "# Markdown", "run_url": "..."}' \
  "$ELEVATOR_API/reports"
```

Reports are shown at http://elevator.lan/reports/, with all HTML in them
escaped, since they can carry text from the network.

### Gitea's webhooks

One system webhook sends every event in every repo to the app, inside
Docker's network, at `http://app:8000/api/gitea`. Gitea may send webhooks to
that host and no other (`GITEA__webhook__ALLOWED_HOST_LIST`). Each delivery
is signed with `GITEA_WEBHOOK_SECRET` from `.env`, which the reconcile
generates; the app refuses anything unsigned or wrongly signed, and ignores
a delivery it has already seen.

The app logs every event (`gitea.push`, `gitea.pull_request.opened`, ...)
under who did it, and turns check results into evidence for the exact commit
they ran on, stale once the code at that commit changes.

Set it up once, in Gitea as the owner: **Site Administration → Integrations →
Webhooks → System Webhooks → Add Webhook → Gitea**, with

- **Target URL:** `http://app:8000/api/gitea`, **POST**, **application/json**
- **Secret:** the value of `sudo grep ^GITEA_WEBHOOK_SECRET= /opt/elevator/.env | cut -d= -f2-`
- **Trigger on:** All events, **Active** ticked

**Test Delivery** on the webhook's page should show a green tick, and a
`gitea.push` entry in the app's log.

## Tasks in the app

Start a task at http://elevator.lan/tasks/ with a repo and a goal. The runner
in `worker` (`worker/runner.py`, the `elevator-runner` service there) picks it
up within 10 seconds and runs a Claude Code session on a fresh clone, at
`/home/ubuntu/tasks/task-N` on the branch `task-N`.

- **Allowed from the start** (the plan's permission table): reading and
  editing its clone, git, read-only shell commands, and running tests. The
  list is `ALLOWED_TOOLS` in `app/core/tasks.py`.
- **Anything else** is refused and becomes a permission question for that
  exact action: answer **no**, **once** (that one action, one time) or **for
  this task** (that action until the task ends).
- **The agent can ask** with options, a recommendation, the cost of being
  wrong, and whether it can be undone.

A question pauses the task until it's answered; no answer means it waits.
Answering resumes the same session with the answers. Grants end with the
task, and **Stop** ends it.

`bin/elevator-worker-sync` installs the runner and its packages (the newest
Claude Agent SDK, downloaded on this machine) in `worker`; the hourly
reconcile runs it. Its log: `lxc exec worker -- journalctl -u elevator-runner -f`.

`bin/elevator-task` still runs a session by hand, outside the app.

## Merging

Only the app merges into protected branches, through its own Gitea account,
`elevator`: an ordinary user, not an admin, since admins skip branch
protection. On http://elevator.lan/pulls/ the owner grants the merge of a
pull request's exact head commit (it lasts 24 hours), then merges. The app
refuses, and logs why, if there's no grant, if the head isn't the granted
commit, or if the commit has no passing checks or a failing one. It asks
Gitea to merge only if the head is still that commit, and a used grant is
gone: a new commit needs a new grant. **Deny** says no to that commit, with
an optional reason: it's logged, any grant for the commit is taken back, the
pull request stays open, and it asks again when it gets a new commit.
The owner keeps Gitea admin rights for
emergencies; a merge made outside the app still shows up in its log.

Make the account and put its token in `.env`, once:

```
sudo docker exec gitea gitea admin user create --username elevator --email elevator@elevator.lan --random-password --must-change-password=false >/dev/null
t=$(sudo docker exec gitea gitea admin user generate-access-token --username elevator --token-name app --scopes write:repository --raw) && sudo sed -i '/^GITEA_APP_TOKEN=/d' /opt/elevator/.env && echo "GITEA_APP_TOKEN=$t" | sudo tee -a /opt/elevator/.env >/dev/null; unset t
sudo bin/elevator-reconcile
```

Then gate the repos it merges in, as in [Repos](#repos).

## Gitea accounts

Registration is off, so accounts are made from the command line. The owner
gets a random password to change at first sign-in:

```
sudo docker exec -it gitea gitea admin user create --admin --username august \
  --email you@example.com --random-password
```

The worker account never signs in to the website; it pushes with a token:

```
sudo docker exec -it gitea gitea admin user create --username worker \
  --email worker@elevator.lan --random-password --must-change-password=false
sudo docker exec -it gitea gitea admin user generate-access-token --username worker \
  --token-name worker --scopes write:repository,write:organization
```

Keep the token somewhere safe: it's shown once. Then, as the owner, open
Site Administration → User Accounts → worker → Edit, and tick **Restricted**,
so the worker sees only repos it's added to.

## Repos

Repos live in the Gitea organization `default`, which shares each one with
both accounts by default:

- **Team `workers`:** `worker`, Write on all repositories, and **Create
  repositories** ticked. It's a Restricted account, so it sees the
  organization's repos and nothing else.
- **Team `apps`:** `elevator`, Read on all repositories, so the app lists
  every repo, its pull requests and its checks.

A repo is **open** or **gated**, and the Tasks page says which:

- **Open**, the default: no rule on `main`. The worker pushes and merges its
  own work.
- **Gated:** only the app merges, with the owner's grant for the exact
  commit (see [Merging](#merging)). In the repo's Settings:
  - **Branches**, a rule for `main`: push whitelist the owner only, merge
    whitelist `elevator` only, required approvals 0 (approval is the grant in
    the app).
  - **Collaborators:** add `elevator` with **Write**. Gitea gives an account
    the most any team or collaborator grants it, so this is on top of the
    team's Read.

`router-analysis` stays under the owner's account, outside the organization,
so the worker never reaches it.

Sessions merge and create repos through two tools the runner gives them,
which call Gitea with the worker's token so the agent never handles it:

- **merge_pull** merges the task's own pull request (its head must be the
  clone's), unless the goal says to leave it for review. A gated repo
  refuses it, and the pull request waits for the owner's grant.
- **create_repo** makes a private repo in `default` with a README on
  `main`. The house rules don't allow it, so the owner is asked first. It
  needs the worker's token to have `write:organization` as well as
  `write:repository`.

To give the worker a new token with both scopes, keeping the proxy's line in
its credentials:

```
sudo docker exec gitea gitea admin user generate-access-token --username worker --token-name worker-$(date +%Y%m%d) --scopes write:repository,write:organization --raw | lxc exec worker --user 1000 --group 1000 --env HOME=/home/ubuntu -- sh -c 'read -r t && umask 077 && grep -v "@elevator.lan%3a3000$" ~/.git-credentials > ~/.git-credentials.new; printf "http://worker:%s@elevator.lan%%3a3000\n" "$t" >> ~/.git-credentials.new && mv ~/.git-credentials.new ~/.git-credentials'
```

## Checking it (step 2)

Make a repo `scratch` as the owner with a README, gate it as in
[Repos](#repos), and add the worker. From another machine, clone as the worker, entering the
token when asked for a password:

```
git -c credential.helper= clone http://worker@elevator.lan:3000/august/scratch.git
cd scratch
git config user.name worker && git config user.email worker@elevator.lan
git commit --allow-empty -m "worker test"
git push origin main
```

The push must be refused because `main` is protected. Pushing the same commit
to a branch (`git push origin HEAD:worker-test`) must work.
