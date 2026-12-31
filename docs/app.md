# The app

Django, in `app/`. It decides and remembers; Gitea stores code and runs
workflows (see "Django and Gitea" in `docs/plan.md`). It's built in slices:
each one is usable on its own, and the question and permission screens wait
until there's real use to design them from.

## How it runs

| Part | Choice |
| --- | --- |
| Where | A fourth compose service, `app`, at `http://elevator.lan/` (Caddy on port 80, Django on `127.0.0.1:8000`) |
| Image | Built on the machine from `app/Dockerfile`: the newest Python image, and the newest Django, gunicorn and WhiteNoise from PyPI |
| Updates | The hourly reconcile rebuilds it with the code it just pulled, and from scratch once a day for new versions |
| Data | SQLite at `/srv/elevator/app/db.sqlite3`. Migrations run on every start |
| Safety | Snapshotted before a new image, in the nightly backup, and health-checked after each reconcile |
| Settings | From `.env`: `DJANGO_SECRET_KEY` (generated once) and `TZ` (the machine's time zone) |

## Who signs in

One owner account, made on the machine (`docs/operations.md`). It's served
over plain HTTP, so it's for the home network only, like everything else here.
Reaching it away from home is still an open question in the plan.

## What it stores

The plan's five records: Task, Grant, Question, Evidence and Log entry. Each
stores who acted and when. Log entries are added, never edited or deleted:
the model refuses, and SQLite triggers make the database refuse too, even raw
SQL. A test fails if a later migration loses the triggers.

## The overview

The home page, http://elevator.lan/, explains the system in four diagrams (a
task from start to finish, the machine, the daily router report, and jobs
with what they can reach) with live indicators on them: tasks waiting on the owner, pull requests to grant,
checks, whether the runner, Gitea and the router report are on time, and each
job's network grants with when they end. The jobs diagram is drawn from the
live data, so a job or grant given in the admin appears within 10 seconds. `core/overview.py` works them out from what the app
knows (the runner's heartbeat as it asks for work, Gitea's events and API,
reports), and the page refreshes them from `/overview.json` every 10 seconds.
Red means it needs the owner, amber that something's wrong.

## Slices

1. **The skeleton.** *Done.* The app running, the five records in
   Django's admin, the append-only log, backups and updates.
2. **Workflow results.** *Done.* An API that workflows call with their runner's job
   token, which can report results but never grant or answer. The router
   report posts its daily result, and the app shows it.
3. **Gitea's webhooks.** *Done.* Pull requests, pushes and finished runs, checked by
   signature, logged, and turned into evidence.
4. **Grants.** *Done.* The app decides which job gets which network
   grant, as Job and Grant records, and writes them to `jobs.json`; a
   systemd path unit runs `bin/elevator-grants` to apply them at once. The
   tokens stay on the machine, and the app keeps only their hashes: it never
   needs a token itself, so it never holds one.
5. **Merging.** *Done.* The app's Gitea account, `elevator`, is the only
   one that merges. On the Pull requests page the owner grants the merge of
   a pull request's exact head commit; the app merges only with that grant
   and passing evidence for the commit, and asks Gitea to merge only if the
   head is still that commit. A grant covers one merge; a new commit needs a
   new grant (step 6's test).
6. **Sessions and questions.** *Done.* The owner starts a task from its
   repo at `/tasks/`, which lists the Gitea repos the app's account can see,
   each with its tasks. The runner in `worker` (`worker/runner.py`) claims it and runs
   a Claude Code session with the Agent SDK on a fresh clone, with the house
   rules (`core/tasks.py`) allowed from the start. A session pauses by ending
   its turn: after asking the owner (the `ask_owner` tool), or when an action
   outside the rules is refused and becomes a permission question for that
   exact action. The owner answers on the task's page (no, once, or for this
   task), and the task resumes in the same session. A restart resumes a task
   that was running (step 7).
7. **Email.** *Tabled.* Questions reach the owner by email when they're away, with a
   link to the page that answers them (never a link that answers by itself).
