# Org-unit categories and silos — plan

Status: **Phases 0–8 built; Phase 9 (rollout) pending** (branch `feature/unit-categories`, Lambda #431). Written
2026-12-02 from a full review of the org-unit RBAC model and every surface that
exposes schedule, job or client data.

## Goal

Incident Response (IR) wants to use CHAOTICA alongside the pentest teams
without either side seeing what the other is *doing*.

- Everyone may know every org unit exists and who is in it.
- What people are working on is only visible to those with permission to see
  that work.
- IR units can share schedules with each other (subject to permissions);
  pentest units see IR people's IR work as **Busy**, and vice versa.
- Some clients are so sensitive that their existence must be hidden from
  everyone not involved with them.
- The permission model is enforced — and verified by tests — everywhere.
- Global ("site") roles are discouraged: nothing in this design depends on
  them, and the new capability is granted per user.

## Decisions (agreed 2026-12-02)

| # | Decision |
|---|---|
| D1 | Units get an optional **category**. A category has an **Is siloed** option. Uncategorised / non-siloed units behave as today. |
| D2 | Silos are **two-way**: IR sees pentest work as Busy too. |
| D3 | Cross-silo visibility: **superusers**, plus a specific permission (`jobtracker.view_all_silos`), granted per user — not bundled into any global role. |
| D4 | Redacted work shows as **Busy**. "Unavailable" keeps its meaning (not available for work: leave, non-working time) and is never used for redaction. |
| D5 | Jobs / phases in another unit stay **403** as today — no role grants cross-unit job access. Guest access (below) is the only exception. |
| D6 | Clients are **visible by default** (so nobody duplicates a client IR already holds), but their **jobs are not**. |
| D7 | A client can be **Restricted**: its existence is known only to people with direct permission on it or who are involved with one of its jobs. Hidden everywhere else (lists, search, autocompletes, filters, billing codes, reports, API, notifications, exports, slot titles). |
| D8 | Units and their membership are visible to all. |
| D9 | A user **borrowed** onto another unit's job is a **guest**: sees that job / phase, nothing more. |
| D10 | Add a **Visibility** page for jobs and phases: exactly who has access and why. |
| D11 | Phases and order below approved. |
| D12 | "Involved" with a restricted client = on the team of one of its jobs, or an account manager / tech account manager on the client (or the job's account / deputy account manager). Nothing else — not unit membership, not `view_all_silos`. |
| D13 | Guests see the job and the phase(s) they're on. Other phases still appear in the job's phase table, **masked** (they exist; no details). |
| D14 | Non-siloed units keep today's behaviour (a colleague's booking on another open unit's job shows its details, though the job page is 403). |
| D15 | Writing a comment on someone's schedule requires scheduling rights over that person. The comment records its author and the **unit** whose scheduling rights it was written under; its visibility follows that unit's silo. Authoring never makes anyone a member of a silo or unit. |
| D16 | Everything is configurable: capabilities via permissions; unit-level decisions (category, silo, schedule sharing) via a **Visibility** section on the category edit page and on the unit edit page (unit settings inherit from the category unless overridden). |

## Today's model (summary of the review)

- Unit roles grant guardian object perms on **their own unit** only
  (`OrganisationalUnit.sync_permissions`). No unit or global role grants
  `can_view_jobs` / `view_job` across units, so job pages are unit-scoped.
- Schedule visibility = `view_users_schedule` on a unit the person belongs to
  (`viewable_schedule_user_pks`). Global Admin / Manager / Service Delivery
  roles hold it globally (see everyone).
- Cross-unit exposure comes from: the job-team guest fallback
  (`JobGuestPermissions`), global `view_client` / `view_project` /
  `view_organisationalunit` on every global role, pages rendering related
  objects unfiltered, and schedule slot titles (client / job / phase) shown to
  anyone who can see the *person*.

## Existing leaks to fix first (Phase 1)

| ID | Leak | Where |
|---|---|---|
| L1 | Overlap/clash warnings list a target's other bookings (client, phase) — and the target user is never checked, so any scheduler can look up anyone. | `_selected_users`, `_check_overlaps`, `logicchecks/overlaps.html`, `move_overlaps.html`, `_move_overlap_check` |
| L2 | Job/phase schedule API defaults to soft scope: anyone on a job's team gets every team member's other bookings, comments, leave type. Scheduler `jobs` / `phases` / `clients` filters widen the people set the same way. | `api/v1/views/jobs.py`, `phases.py`, `_filter_users_on_query` |
| L3 | Schedule history shows every item of an action if any one person in it is visible. | `describe_action_details`, `selectors/schedule.py:schedule_history` |
| L4 | Client detail Jobs tab renders `client.jobs.all` (all units). Client schedule / onboarding exports need only global `view_client`. | `client_detail.html:314`, `views/client.py` |
| L5 | Profile page shows anyone's jobs, reports, utilisation to any global-role holder; `user_feedback_summary` is login-only. | `chaotica_utils/views/user_management.py` |
| L6 | Team debrief shows members' bookings without a schedule check; WebSocket perms checked only at connect (job/phase groups get unfiltered upserts); edit modals pass when no unit governs a slot. | `views/team.py`, `consumers.py`, `broadcast.py`, `_verify_slot_unit_access` |
| L7 | Comments are never scoped to the job/project in scoped schedules; project schedule needs only global `view_project`. | `collect_schedule_slots`, `api/v1/views/jobs.py` project schedule |
| L8 | Scheduler filter's job / phase / project / org-unit querysets are unscoped: `?jobs=<pk>` echoes any job's label. | `SchedulerFilter` |
| L9 | Projects are visible to everyone (global `view_project`); `ProjectAutocomplete` is login-only. | `views/project.py`, `autocomplete.py` |
| L10 | Search returns all billing codes; `BillingCode.for_user` exposes every code of a shared client. | `selectors/search.py`, `models/financial.py` |
| L11 | Job level list has no login check (anonymous visitors see level names and head counts). | `chaotica_utils/views/job_levels.py:job_level_list` |
| L12 | "Clear range" lets a scheduler of a person's unit clear that person's bookings on other units' jobs, and anyone who can schedule any unit clear someone in no unit. (Found fixing L1; "Clear and book" had the same hole and was fixed with L1.) | `clear_scheduler_range`, `_verify_users_schedulable` |
| B1 | Phase feedback edit / delete raise `TypeError` for an anonymous visitor (500 before the login check). | `phase_feedback_edit`, `phase_feedback_delete` |
| B2 | Any signed-in user can create report categories (no permission check); GET renders a missing template. | `reporting/views/reports.py:create_category` |
| R1 | Any signed-in user can invite people while `INVITE_ENABLED` (default on). Decided: needs `manage_user`. | `chaotica_utils/views/auth.py:user_invite` |
| S1 | Signed-out callers are untrusted and may do nothing but sign in / sign up / reset a password (decided 2026-12-07). Sign-in becomes the default for every view (`SignInRequiredMiddleware`); opting out is a reviewed `@login_not_required`. | `chaotica/settings.py` MIDDLEWARE |

Found by the Phase 0 URL inventory (`chaotica_utils/tests/test_url_access_inventory.py`),
which requests all ~530 routes as an anonymous visitor and as a signed-in user
with no permissions. Its allowlists name each known leak; removing the entry is
part of the fix.

## Org-unit permission bugs (Phase 2)

| ID | Bug |
|---|---|
| P1 | Leavers can create jobs in / move jobs into a unit they've left (unit choices ignore `left_date`, `clean` doesn't re-check). |
| P2 | Perms not revoked when a membership is hard-deleted (no `post_delete`; nightly sync only iterates current members), when `roles` change outside the views, or when a lead is removed (`post_remove` not handled; Manager role kept and returns on rejoin). |
| P3 | Roles without `view_organisationalunit` (TQA / PQA / Scoper / Scheduler) can't load their own unit's stats / jobs / board partials. |
| P4 | Unit stats show revenue on `can_view_jobs` instead of `can_view_loaded_costs`. |
| P5 | Global `manage_members` mostly ignored; `assignable_roles` reads direct perms only; `can_manage_framework_job` held by no unit role (task #110). |
| P6 | UI / API drift on job visibility: `can_view_job` vs `_scope_jobs` vs `phases_visible_to` (guest fallback, `view_job`, `created_by`, `scoped_signed_off_by`); `JobScheduleView` / `PhaseScheduleView` lack the guest fallback; autocompletes and search exclude guest jobs. One function must decide. |
| P7 | Daily 07:30 cron resets custom role perms (task #99) — optional here. |
| P8 | `user_has_unit_perms(obj=None)` falls back to a *global* `has_perm`, bypassing `accept_global_perms=False`. |

## Design

### Models

- `UnitCategory`: name, slug, description, order, `is_siloed` (bool, default
  False), `share_schedules` (bool: members with `view_users_schedule` on any
  unit in the category see all its units' schedules).
- `OrganisationalUnit.category` (nullable FK, `SET_NULL`), plus unit-level
  overrides `silo_mode` and `share_schedules_mode` (inherit / on / off;
  default inherit). Both edited in a **Visibility** section of the unit and
  category edit pages, which also explains the effective result.
- `Client.is_restricted` (bool, default False).
- `TimeSlotComment.created_by` and `TimeSlotComment.unit` (nullable FKs):
  the author, and the unit whose scheduling rights it was written under (D15).
- Global permission `jobtracker.view_all_silos`, assigned per user from the
  in-app user management page (never via a global role by default).
- Setting `UNIT_SILOS_ENABLED` (CONSTANCE, default False) gates the
  redaction so it can ship dark, be configured, then switched on.

### The policy (`jobtracker/silo.py` — the only place these rules live)

- **Silo key** of a unit: its category's pk if the category is siloed, else
  `OPEN`. A viewer's keys: the keys of their current units (a user with no
  units holds `OPEN`).
- **Owning key of a slot**: delivery → the job's unit; project → the
  project's unit; anything else (internal, leave, unavailability) is
  *person-level* and not redacted by silo (D4: leave stays "Unavailable"
  wherever the person's schedule is visible today).
- **Detail rule** — the viewer sees a work slot's details iff any of:
  own slot · superuser / `view_all_silos` · may view the slot's job
  (`can_view_job`, the single job gate from P6) · slot key ∈ viewer keys
  (and the client isn't restricted).
  Otherwise the slot is rendered as **Busy**: start/end only, neutral colour,
  no title / slot type / phase / project / client / links, not editable.
- **Restricted clients**: slot details on a restricted client's job require
  the job gate — silo membership alone isn't enough.
- **Comments**: writing one requires scheduling rights over the person (D15).
  A comment's key is its `unit`'s key; visible iff it's in the viewer's keys
  (or the viewer has cross-silo access). Legacy comments without a unit take
  the person's siloed key if they have one, else `OPEN`. Hidden comments are
  omitted (not Busy — they're notes, not time).
- **People presence** (who appears on a scheduler) is unchanged:
  `view_users_schedule`, plus category `share_schedules` (Phase 6).
- **Booking**: you can only book / move / edit people you can see; booking
  someone onto another silo's job requires them to be a member of a unit in
  that silo (or the job's unit), so cross-silo borrowing is deliberate.
- **Guests (D9, D13)**: a borrowed user sees the job and the phase(s) they're
  on; the job's other phases are listed masked; the team's other work follows
  the detail rule (tightens `JobGuestPermissions`).
- **Restricted client visibility (D12)**: superuser, direct object perm on the
  client, the client's account / tech account managers, or someone on the
  team (incl. account / deputy account manager) of one of its jobs. Every
  client queryset goes through `policy.scope("client.view")`, which applies
  it.
- **Explain** (`policy.explain(job_or_phase)`) returns, per user, the access
  they have and why (unit role X on unit Y, guest via booking, direct perm,
  superuser, cross-silo) — computed from the same rules, used by the
  Visibility page and by tests.

### Surfaces the redaction must cover (Phase 5)

Schedule payload (`build_schedule_payload`, `ScheduleTimeSlotSerializer`
display + refs) · `/api/v1/schedule/` (+ resources, bounds) · timeslots /
timeslot-comments APIs · `users/{id}/schedule` · `me/schedule` (own — no
change) · job / phase / project schedule APIs · deltas · WebSocket upserts
(redacted **per recipient**, perms re-checked, not only at connect) ·
global / profile scheduler XLSX (titles, comments, Bookings sheet) · profile
schedule feeds · schedule history details · overlap / move warnings ·
team debrief · scheduling assistant (pinned people) · calendar feeds (own
data — no change) · rm_sync (external; out of scope, note only).

## Phases

| Phase | Content | Behaviour change |
|---|---|---|
| 0 | Characterisation tests: access matrix (viewer roles × target unit × surface) + a URL-inventory test that every view declares an authorization gate. | None |
| 1 | Fix L1–L10, one commit each. | Closes existing leaks |
| 2 | Fix P1–P6 (P7 optional, P8), one commit each; single job-visibility function. | Fixes unit RBAC |
| 3 | `UnitCategory` model + management UI, unit list grouped, API, `view_all_silos` perm + per-user grant UI, `Client.is_restricted` field (no enforcement yet), `TimeSlotComment.created_by`. | None |
| 4 | `jobtracker/silo.py` + `policy.explain`, exhaustive unit tests (multi-unit people, guests, restricted clients, flag off = today). | None (not wired) |
| 5 | Wire redaction into every surface above, behind `UNIT_SILOS_ENABLED`. | Behind flag |
| 6 | Category `share_schedules`. | Behind flag |
| 7 | Restricted clients enforced everywhere; guests limited to their phase(s). | Restricted: per client |
| 8 | Visibility page for jobs / phases. | New page |
| 9 | Rollout: security review of the diff, full suite, staging copy of prod with the flag on, then prod. | — |

## Progress

- **Phase 0 done (2026-12-02).** `chaotica_utils/tests/test_url_access_inventory.py`
  (all routes, anonymous + no-permission user, with another unit's data seeded)
  and `jobtracker/tests/test_access_matrix.py` (two units sharing a client:
  9 rules that hold today, 7 known leaks as tagged expected failures — L1, L2,
  L3, L4, L5 ×2, P1). Run with `ACCESS_MATRIX_STRICT=1` to see why each
  expected failure fails. Remaining items (L6–L11, P2–P8, B1, B2) get their
  matrix test as the first step of their fix.
- **Phase 1 (2026-12-07).** Signed-out callers reach nothing but sign-in /
  sign-up / password reset (S1, `SignInRequiredMiddleware`; the inventory pins
  the opt-outs). L11, B1, B2, R1 fixed. The leak fixes share one rule,
  `jobtracker.utils.SlotDetailVisibility`: a viewer sees what a booking is
  when they may see that person's schedule or the booking's job; otherwise
  it's "Busy" (work) or "Unavailable" (leave). Applied to clash warnings
  (L1), job / phase / project schedules, polled deltas and live updates
  (L2, L6, L7), schedule history items (L3) and the team debrief (L6).
  Client pages / exports list only viewable jobs (L4); profiles only
  viewable jobs and reports, stats for schedule viewers and managers,
  feedback summary for self / managers (L5). Scheduler filter, project
  lookup and billing codes follow the list rules (L8, L9, L10). "Clear and
  book" and "Clear range" leave bookings the scheduler can't schedule (L1,
  L12). Phase 5's silo redaction extends `SlotDetailVisibility` rather than
  adding a second rule.
- **Phase 2 (2026-12-09).** P1 (leavers' job forms), P2 (revocation on
  membership delete / role change / lead removal, and a full sync revokes
  stray grants), P3 (unit partials for every role of the unit), P4 (revenue
  needs `can_view_loaded_costs`), P5 (member management and framework
  assignment are unit permissions only), P6 (`jobtracker/job_visibility.py`:
  one job / phase rule for pages, lists, pickers, search and the API), P8
  (object-less unit checks ignore global grants). P7 (the daily reset of
  customised default roles) left as is: it's what rolls out P5's role change.
  Also fixed bug #114 (creating a schedule comment failed after saving).
- **Phase 3.** `UnitCategory` (+ unit `category`, `silo_mode`,
  `share_schedules_mode`), category pages, grouped unit list, Visibility card
  on the unit form (editable only with `change_unitcategory`), API
  `unit-categories/`; `view_all_silos` granted per user from the user menu
  (superusers, or user managers who hold it; audited); `Client.is_restricted`
  (anyone may restrict, lifting needs `assign_account_managers_client`);
  `TimeSlotComment.created_by` / `unit`. `UNIT_SILOS_ENABLED` (off).
- **Phase 4.** `jobtracker/silo.py` (keys, detail rule, comments, restricted
  clients) and `policy.explain` (`jobtracker/explain.py`).
- **Phase 5.** `SlotDetailVisibility` applies the silo rule on every surface
  listed above, plus the raw `timeslots/` and `timeslot-comments/` APIs and
  the profile schedule feed. The scheduling assistant shows no booking
  details (times and counts only), so it needed no change.
- **Phase 6.** `share_schedules`: `viewable_schedule_user_pks` adds the
  category's other sharing units.
- **Phase 7.** Restricted clients: `silo.visible_clients` on lists, pickers,
  filters, search, billing codes, projects, contacts, frameworks, reports and
  the API; `RestrictedClientMiddleware` 404s every `client/<slug>/` page; the
  job rule ignores unit roles on a restricted client's job for the
  uninvolved; notifications skip them. Guests see only their phases (others
  masked on the job page, refused, Busy on schedules).
- **Phase 8.** `⋯ → Visibility` on jobs and phases (superusers and the
  unit's member managers), from `policy.explain`, which is tested to agree
  with the enforced rules.
- Everything from Phase 5 on is behind `UNIT_SILOS_ENABLED`.
- **Phase 9 (in progress).** Independent code-only security review done
  (2026-12-09): six confirmed gaps, all fixed with tests (unit board / jobs
  tab, dashboard, alarms and projects naming restricted clients; guests
  reaching job-wide schedule views; the onboarded-clients filter; client
  merge lifting a restriction; unscoped client pickers), plus live-update
  visibility refreshed every 60s and the global `view_job_schedule` branch
  dropped. Full suite: same 55 pre-existing failures as `main`, nothing new.
  Still to do: a staging copy of prod with the flag on, then prod.

## Verification

- Every phase lands with tests; the Phase 0 matrix is extended as rules
  change so the intended access is written down as assertions.
- The URL-inventory test fails if a new view has no explicit gate.
- The Visibility page doubles as a manual audit tool.
- A final independent security review (fresh reviewer, code only) before the
  flag is enabled in production.
