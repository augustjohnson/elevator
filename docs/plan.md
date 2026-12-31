# Elevator decisions and build plan

Dec 29, 2026 · @August

Elevator is a self-hosted app where one person works with AI agents in live sessions that produce ideas or code. Agents work freely inside an isolated machine, and nothing leaves it without permission.

## The system

| Part | Job | Credentials it holds |
| --- | --- | --- |
| App (Django) | Sessions, grants, questions, log | All of them |
| Repos (Gitea) | Code, pull requests, workflows and their runs | Its own accounts only |
| Workers (virtual machine) | Run agents and tests | One short-lived token per task |
| Model provider | Inference, outside our control | None of ours |

Every task has five parts:

- **Goal:** what we want, and what is out of scope
- **Context:** the notes, code and past decisions it needs
- **Budget:** what it is worth spending, including which model
- **Permission:** what it may touch, and until when
- **Evidence:** how we know it worked

## Decided

August has settled these. Implementation should not reopen them.

- The project is called Elevator. Everything inside it has a plain, generic name.
- It is self-hosted, with inference from a major provider.
- Django for the app, for its flexibility. Gitea for code, to avoid depending on an outside host.
- The main interface is a live session, similar to Claude Code, with guardrails on what comes out.
- There is one kind of session. Its output can be ideas or code.
- The five parts are named Goal, Context, Budget, Permission and Evidence.
- It is mostly for software projects.
- It runs on a spare AMD machine with Ubuntu Server.
- SSH accepts passwords as well as keys. The machine is reachable only from the home network.
- Everything updates itself to the newest version: Ubuntu daily, rebooting at midnight when needed, and Gitea and other services within the hour. Data is snapshotted before each service update.
- Network access is granted by name, per job. Each name lists the hosts it allows, and a job reaches only the names it was granted. The first names are `gitea`, `model`, `python-packages`, `node-packages` and `github-read`.
- Network grants are enforced outside the worker. Its network reaches only Gitea and two proxies on the machine: one allows only the job’s granted hosts and logs every request, the other adds the model key, so the key never enters the worker.
- LXD runs the worker virtual machines. The agent and the checks that judge its work run in separate ones, so the agent can’t tamper with the results.
- The first job is a deterministic analysis of the router’s log: a scheduled workflow, not a session, so no model reads it and it never leaves the house. The router sends its log to the machine, which accepts it only from the router. The workflow runs in its own LXD container, `router-jobs`, whose runner serves only the `router-analysis` repo and sees the log as a read-only mount. Agents never read the router’s log: `worker` isn’t a collaborator on that repo, and the log is mounted nowhere else.
- Repos live in the Gitea organization `default`. By default the worker may push to, merge into and create its repos, and the app’s account may read them. A gated repo protects its default branch, and only the app merges there, with the owner’s grant for that exact commit. `router-analysis` stays outside the organization. Gitea is never exposed to the internet.
- Inference uses the owner’s Claude Pro subscription, through Claude Code. The model proxy holds the subscription token. Workers share its usage limits with the owner’s own use, and there is no per-request cost to cap.
- Versions are plain numbers, with no codenames.

## The machine

| Part | Details |
| --- | --- |
| Board | Gigabyte B450M DS3H WIFI, BIOS F64 |
| CPU | AMD Ryzen 5 5600G, 6 cores, 12 threads |
| Memory | 6.6 GB usable after graphics, probably 8 GB installed; tight once a worker VM runs |
| Disk | 466 GB SSD; the root volume uses 98 GB, the rest is unallocated |
| OS | Ubuntu Server 26.04 LTS |
| BIOS | SVM Mode on, AC BACK set to Always On, ErP off |
| Network | Wired, with a static lease and DNS name on the OpenWrt router |
| Router log | Received over syslog (UDP 514) from the router only, in `/var/log/router/`, kept 30 days |

The router rejects everything inbound from the internet, on IPv4 and IPv6, with no port forwards. The machine runs no firewall of its own. Devices on the home network can all reach each other, so a worker's isolation must come from the machine, not the router.

## Decided from Claude’s recommendations

August said yes to these on Dec 29, 2026, three of them with changes. They are sorted by how hard they would be to change later.

| Decision | Why | Cost to change |
| --- | --- | --- |
| Permission is enforced by plain code in the app, never by a prompt or a model | An agent can be tricked; a code check can’t be talked around | High |
| The app holds every credential, including the model key, and passes requests along | A compromised worker has nothing worth stealing, and spending has one cap | High |
| One owner per install, but every record stores who acted | Skips accounts and roles now, and leaves room for family later | High |
| A change can’t edit the checks that judge it without the owner’s approval. Gitea enforces this with protected file patterns on tests, CI config, linter config and lockfiles | Otherwise an agent can pass by weakening the test | High |
| Agents and test runs live in a virtual machine, never on the host | Tests run code that an agent wrote | Medium |
| Claude Agent SDK for sessions, behind one thin module | File editing, shell and resumable sessions come built in; the cost is a tie to Claude | Medium |
| Evidence expires when the code or a dependency changes. A model change expires only claims a model judged | Keeps claims true after the task ends, without rerunning every test on each model upgrade | Medium |
| SQLite for both the app and Gitea | One app makes small writes; PostgreSQL can wait for a real need | Low |
| No “always allow” button; standing rules are written on a rules page | Permissions otherwise pile up unnoticed | Low |
| Email through Fastmail for notifications. A link in an email opens a page to confirm on, and never approves anything by itself | No new app or account; T-Mobile’s email-to-text no longer works. Link scanners open links automatically | Low |

## Permission rules

A grant is one sentence with four parts: *this task* may *push code* to *the recipe site repo* until *the task ends*. If any part can’t be filled in, the grant is too vague to give. Network grants use the same sentence with a name as the target: *this task* may *reach python-packages* until *the task ends*.

| Allowed from the start | Asks first | Never grantable |
| --- | --- | --- |
| Read the task’s repo | Add a package | Change its own grants |
| Edit its own copy | Reach a new website | Edit or delete the log |
| Run tests | Deploy | Read stored credentials |
| Save notes | Delete data |  |
| Push to its own branch | Change the checks |  |
| Merge in an open repo | Merge in a gated repo |  |
|  | Create a repo |  |

1. No matching grant means no.
2. The owner can answer a question with no, once, or for this task.
3. No answer means the action waits. Silence is never approval.
4. An approval covers one exact action. If the action changes, it must be asked again.
5. An agent that starts another agent can pass on only what it already has.
6. Grants end with the task.
7. Every check is logged, including refusals.

## Records to store

Five records cover version 0.1. Every one also stores who acted and when.

| Record | Main fields |
| --- | --- |
| Task | Goal, out of scope, budget, repo, status, model used |
| Grant | Task, action, target, expiry, the question that created it |
| Question | Task, options, recommendation, cost of being wrong, whether it can be undone, answer, reason |
| Evidence | Task, claim, check run, commit, result, what makes it stale |
| Log entry | Task, event, details; entries are added, never edited |

Copy each log entry to a second machine that the app can add to but not change.

## Django and Gitea

Django decides and remembers. Gitea stores code and runs workflows. The line between them: **a session thinks, a workflow repeats.**

| | Session, in Django | Workflow, in Gitea Actions |
| --- | --- | --- |
| For | Work that needs judgment or may stop to ask | Work that runs the same way every time |
| Defined in | A task | YAML in the repo, reviewed like code |
| Started by | The owner, or a workflow asking for a task | A push, a pull request, a schedule, or Django |
| Runs on | A worker VM, through the Agent SDK | The checks runner |
| Can ask the owner | Yes, and waits for the answer | No; it passes or fails |
| Examples | Write a feature, plan a change | Run the checks, rerun stale evidence, merge once granted |

An agent never runs as a workflow step: that would put it on the checks runner and around its grants. A workflow that needs agent work asks Django for a task, which gets grants and questions like any other.

### Where each thing lives

| Thing | Lives in | The other side |
| --- | --- | --- |
| Code, checks and workflows | Gitea | Django reads them and never edits them |
| Network grant names (`network.toml`) | Git | Django reads them |
| Tasks, grants, questions, evidence and the log | Django’s database | Workflows read and write them only through Django’s API |
| Standing rules | Django’s rules page | |
| Schedules | Workflow YAML | Django has no scheduler of its own |
| Run logs | Gitea | Evidence keeps the result and a link |
| Credentials | Django | Gitea holds its own accounts only, and workflows use no repo secrets, which any workflow in the repo could read |

### How they talk

- **Gitea to Django:** webhooks for pull requests, pushes and finished workflow runs. Django checks each one’s signature, logs it, and turns check results into evidence.
- **Django to Gitea:** Django’s own Gitea account, through the API. It opens and merges pull requests, starts workflows, and gives each task its own short-lived Gitea token.
- **Workflows to Django:** the runner signs in with its job token, which can create a task or report a result, but can never grant or answer a question.

### Merging

- In an open repo the worker merges its own work. In a gated repo, Django’s account is the only one allowed to merge into the protected branch, and it merges only with a grant for that exact commit. Gitea enforces who; Django decides whether.
- Changing the checks (workflows, tests, linter config, lockfiles) asks first in Django, and Gitea’s protected file patterns stop it happening any other way.
- The owner keeps Gitea admin rights for emergencies. A merge outside Django still arrives as a webhook, and is logged as one.

### Watching

If Gitea is down, workflows stop without a word. Django emails the owner when a scheduled run it expects hasn’t reported in.

### Check before relying on

- Gitea 29 can start a workflow through its API.
- Gitea 29 honors `concurrency`. Until that’s confirmed, a workflow that must not overlap takes a lock.
- Gitea ignores a job’s `environment`, so deployment approvals are grants in Django, never Gitea environments.

## Build order

Each step ends with a test. Don’t start the next one until it passes.

1. **Prepare the machine.** Install Ubuntu Server LTS, turn on virtualization and power-on after an outage, add an SSH key, and set a fixed local address. *Done Dec 30, 2026.*
   - Test: `/dev/kvm` exists and `kvm_amd` is loaded, and nothing is reachable from the public internet.
2. **Set up Gitea.** Add a separate worker account and protect `main`. *Done Dec 30, 2026.*
   - Test: the worker account tries to push to `main` and is refused.
3. **Set up the worker machine.** An LXD virtual machine on its own network, the proxy for named network grants, the model proxy, and Claude Code and the test runner inside the machine. *Done Dec 31, 2026.*
   - Test: it opens a pull request with check results, it can’t reach other devices at home or hosts outside its grants, and no model key is visible inside it.
4. **Set up backups.** Copy Gitea off the machine every night. *Done Dec 31, 2026:* nightly to the Synology, which the machine can add to but never overwrite or delete from.
   - Test: a full restore works on another machine.
5. **Use it for a week.** Write down every wrong question and every missing one. *Tabled Dec 31, 2026:* the owner moved on to the app. The question and permission screens wait until there's real use to design them from.
   - Test: the list exists. It becomes the spec for step 6.
6. **Build the smallest app.** Tasks, grants, questions and the log, with one protected action: merging. Built in slices; see `docs/app.md`. *Done Dec 31, 2026.*
   - Test: a merge without a grant fails, and so does a merge after the code changes.
7. **Move sessions into the app.** Questions appear in the session, or by email when the owner is away. *Sessions done Dec 31, 2026. Email tabled: it needs a way to reach the app from away, still an open question below.*
   - Test: a session pauses on a question and resumes the next day.
8. **Make evidence expire.** Checks run again when something they depend on changes.
   - Test: a dependency update reruns the right checks without being asked.

## Not now

- The paperback look
- A family interface, possibly called El
- Several agents working together
- Suggested rules based on past answers

## Open questions

- [x] What are the machine’s CPU, memory and disk? See [The machine](#the-machine).
- [x] Which small repo goes first? `router-analysis`, for the router’s log.
- [x] What is the monthly cap on model spending? None: the Pro subscription’s usage limits are the cap.
- [ ] Should every new package ask first, or only ones that ship to users?
- [ ] Which network grants does a job get by default? `gitea` always; should `model` be default too?
- [ ] How does the owner answer questions away from home, when nothing is reachable from the public internet: a private network such as Tailscale or WireGuard, or replies by email?
