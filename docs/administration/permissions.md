# Permission Model

Permissions in CHAOTICA are managed through a layered approach combining role-based and object-level access control.

| Layer | Mechanism | Scope | Defined in |
|---|---|---|---|
| **Global Roles** | Django Groups | Site-wide | `chaotica_utils.enums.GlobalRoles` |
| **Organisational Unit Roles** | Django Guardian (object-level) | Per unit and its jobs | `chaotica_utils.enums.UnitRoles` |
| **Object-Level Permissions** | Django Guardian (per object) | Individual clients, services, etc. | Model `Meta.permissions` |
| **Job Guest Access** | Computed at request time from the job team | Per job | `jobtracker.enums.JobGuestPermissions` |

## How Permissions Are Enforced

- **Signed-out requests get nothing.** Every page requires sign-in by default (`SignInRequiredMiddleware`). The only exceptions are sign-in, sign-up, password reset, the session check, the maintenance page, the health check (which has its own key), calendar feeds (whose secret key in the URL is the credential), ADFS / OAuth2 sign-in endpoints and the API's `meta` endpoint. A new page is closed to signed-out callers unless it's deliberately marked `@login_not_required`, and the URL inventory test fails if the list of exceptions grows.
- **Global permissions** are assigned to Django Groups (prefixed with `GLOBAL_GROUP_PREFIX` from settings). When a user is assigned a global role, they are added to the corresponding group.
- **Unit permissions** are assigned per-object via [Django Guardian](https://django-guardian.readthedocs.io/). When a user's unit membership or roles change, `OrganisationalUnit.sync_permissions()` reconciles their guardian permissions against what their roles grant.
- **Views** use decorators such as `@permission_required`, `@unit_permission_required_or_403`, and `@job_permission_required_or_403` to check access.

### What a denied request returns

Access denials behave consistently regardless of which decorator or mixin guards
the view:

- **Not logged in →** redirected to the login page (`/auth/login/?next=…`) so the
  user can authenticate and continue.
- **Logged in but lacking the permission →** an **HTTP 403** (the `403.html`
  page), *not* a login redirect.

This is enforced centrally: `get_unit_40x_or_None` (used by the unit/job
decorators and the `Unit`/`Job` CBV mixins) redirects anonymous users before any
403; guardian-based CBVs use `SecurePermissionRequiredMixin`
(`chaotica_utils/mixins.py`) and guardian-decorated function views use the
`permission_required_or_403` wrapper in `chaotica_utils/decorators.py`, both of
which apply the same rule. `@superuser_required` follows it too.

---

## Viewing Permissions (Visibility UI)

Three **read-only** views make the permission model legible in-app. They derive
from **live state** (Django `Group.permissions` and guardian object permissions)
rather than re-printing the `enums.py` definitions, so they also surface any drift
between what the code seeds and what is actually assigned. None of them edit
anything — assignment stays in the role-assignment modals and the Django admin.

### Permissions matrix

*Admin menu → Permissions* (`permissions_matrix`, Global Admin only). A
role × permission matrix with two tabs:

- **Global Roles** — one column per `Global: *` Django group, rows grouped by
  `app · model`, a check where the role grants the permission.
- **Unit Roles** — the same layout sourced from the DB-backed
  `OrganisationalUnitRole.permissions`.

### Per-user effective permissions

A **Permissions** tab on each user's profile, shown **only to Global Admins**. It
resolves the user's effective permissions from live state: their global role
group(s) and, for every active organisational-unit membership, the guardian
object permissions granted by their roles in that unit.

### Per-unit roles & permissions

A **Roles & Permissions** tab on each organisational unit's detail page, visible
to anyone who can `manage_members` on that unit. It shows a members × roles grid plus a legend of the
permissions each unit role grants.

The shared `group_permissions()` helper (`chaotica_utils/utils`) powers the
grouped, humanised permission lists used across all three views.

---

## Global Roles

Global roles determine what a user can do across the entire site. They are stored as Django Groups and managed via the `GlobalRoles` class in `chaotica_utils/enums.py`.

Every user is assigned exactly one global role. The **default role** for new users is `USER`.

Someone who has no global role yet (pre-loading, the CSV import and RM sync
grant `USER`; a plain SSO sign-in does only with the `SSO_GRANT_DEFAULT_ROLE`
setting on, off by default) still gets the **Jobs** list and
**Organisational Units** for the units where they hold a unit role, so a lead
can reach their unit. `manage.py grant_default_global_role` backfills `USER`
onto everyone who has no global role.

| Constant | Value | Display Name | Colour |
|---|---|---|---|
| `ANON` | 0 | Anonymous | light |
| `ADMIN` | 1 | Admin | danger (red) |
| `DELIVERY_MGR` | 2 | Manager | warning (yellow) |
| `SERVICE_DELIVERY` | 3 | Service Delivery | success (green) |
| `SALES_MGR` | 4 | Sales Manager | info (blue) |
| `SALES_MEMBER` | 5 | Sales Member | info (blue) |
| `USER` | 6 | User | secondary (grey) |

### Global: Admin

User management, site settings, and activity logs. (Impersonation is **superuser-only** - see [Impersonation](#impersonation).)

| Area | Permissions |
|---|---|
| Clients | View, Add, Change, Delete, Assign Account Managers |
| Framework Agreements | View, Add, Change, Delete |
| Contacts | View, Add, Change, Delete |
| Services | View, Add, Change, Delete |
| Teams | View, Add, Change, Delete |
| Skill Categories | View, Add, Change, Delete |
| Skills | View, Add, Change, Delete, View Users |
| Organisational Units | View, Add, Change, Delete, View User Schedules (managing a unit's members is a unit role: Manager or Service Delivery) |
| Unit Categories | View, Add, Change, Delete (and so a unit's category and silo settings) |
| Scheduling | Revert Any Schedule Change (`revert_any_scheduleaction`) |
| Qualifications | View, Add, Change, Delete, View Users |
| Workflow Tasks | View, Add, Change, Delete |
| Leave | Manage Leave |
| Billing Codes | View, Add, Change, Delete |
| Projects | View, Add, Change, Delete |
| Users | Manage User (includes inviting people), Impersonate Users (unused - see [Impersonation](#impersonation)), Manage Site Settings, View Activity Logs |
| Reports | Add report categories (`add_reportcategory`) |

### Global: Manager (Delivery Manager)

Focused on delivery operations — full service and team management, skills, qualifications, billing, and leave management. Read-only access to clients.

| Area | Permissions |
|---|---|
| Clients | View |
| Framework Agreements | View |
| Contacts | View |
| Services | View, Add, Change, Delete |
| Teams | View, Add, Change, Delete |
| Skill Categories | View, Add, Change, Delete |
| Skills | View, Add, Change, Delete, View Users |
| Organisational Units | View, View User Schedules |
| Qualifications | View, Add, Change, Delete, View Users |
| Workflow Tasks | View |
| Leave | Manage Leave |
| Billing Codes | View, Add, Change, Delete |
| Projects | View, Add, Change, Delete |
| Users | Manage User |

### Global: Service Delivery

Client and framework management with service delivery focus. Read-only access to services, skills, and qualifications.

| Area | Permissions |
|---|---|
| Clients | View, Add, Change, Delete, Assign Account Managers |
| Framework Agreements | View, Add, Change, Delete |
| Contacts | View |
| Services | View |
| Teams | View, Add |
| Skill Categories | View |
| Skills | View, View Users |
| Organisational Units | View, View User Schedules |
| Qualifications | View, View Users |
| Workflow Tasks | View |
| Leave | Manage Leave |
| Billing Codes | View, Add |
| Projects | View |

### Global: Sales Manager

Client and commercial management with full billing code access.

| Area | Permissions |
|---|---|
| Clients | View, Add, Change, Delete, Assign Account Managers |
| Framework Agreements | View, Add, Change, Delete |
| Contacts | View, Add, Change, Delete |
| Services | View |
| Teams | View, Add |
| Skill Categories | View |
| Skills | View, View Users |
| Organisational Units | View |
| Qualifications | View, View Users |
| Billing Codes | View, Add, Change, Delete |
| Projects | View, Add, Change |

### Global: Sales Member

Client creation and contact management. Limited to viewing most other areas.

| Area | Permissions |
|---|---|
| Clients | View, Add |
| Framework Agreements | View, Add |
| Contacts | View, Add, Change, Delete |
| Services | View |
| Teams | View, Add |
| Skill Categories | View |
| Skills | View, View Users |
| Organisational Units | View |
| Qualifications | View, View Users |
| Billing Codes | View, Add |
| Projects | View, Add, Change |

### Global: User

Baseline access for all authenticated users (assigned by default). Mostly
read-only, but every user can create projects and create/own their own reports.

| Area | Permissions |
|---|---|
| Clients | View |
| Framework Agreements | View |
| Contacts | View |
| Services | View |
| Teams | View, Add |
| Skill Categories | View |
| Skills | View, View Users |
| Organisational Units | View |
| Qualifications | View, View Users |
| Billing Codes | View |
| Projects | View, Add |
| Reports | View, Add (create + own) |

---

## Organisational Unit Roles

Unit roles grant permissions scoped to a specific organisational unit and its jobs. They are enforced via Django Guardian object-level permissions against the `OrganisationalUnit` instance.

A user can hold **multiple roles** within a unit. Their effective permissions are the union of all assigned roles. Roles are defined as `OrganisationalUnitRole` model instances, seeded from defaults in `UnitRoles.DEFAULTS` (`chaotica_utils/enums.py`).

When a membership or role changes, `OrganisationalUnit.sync_permissions()` automatically adds or removes guardian permissions to match.

### Role Definitions

| Constant | Value | Display Name | Colour | Default | Manager |
|---|---|---|---|---|---|
| `PENDING` | 1 | Pending Approval | secondary | No | No |
| `CONSULTANT` | 2 | Consultant | primary | **Yes** | No |
| `SALES` | 3 | Sales | success | No | No |
| `SERVICE_DELIVERY` | 4 | Service Delivery | info | No | No |
| `MANAGER` | 5 | Manager | danger | No | **Yes** |
| `TQA` | 6 | Tech QA'er | info | No | No |
| `PQA` | 7 | Pres QA'er | info | No | No |
| `SCOPER` | 8 | Scoper | info | No | No |
| `SUPERSCOPER` | 9 | Super Scoper | info | No | No |
| `SCHEDULER` | 10 | Scheduler | info | No | No |

**Default Role**: Consultant — automatically assigned when a user joins a unit.

**Manager Role**: Manager — grants `manage_role` flag, allowing the user to manage other members.

### Notification Pool Roles

These roles do not grant operational permissions. They control which users are included in notification pools for specific activities.

| Constant | Value | Display Name | Permission |
|---|---|---|---|
| `POOL_SCHEDULER` | 11 | Scheduling Pool | `notification_pool_scheduling` |
| `POOL_SCOPER` | 12 | Scoping Pool | `notification_pool_scoping` |
| `POOL_TQA` | 13 | TQA Pool | `notification_pool_tqa` |
| `POOL_PQA` | 14 | PQA Pool | `notification_pool_pqa` |

### Pending

No permissions. The user's membership is awaiting approval.

### Consultant

The default role for delivery consultants. Grants basic job access and delivery capability.

| Permission | Description |
|---|---|
| `can_view_jobs` | Can view jobs |
| `view_job_schedule` | View a job's schedule |
| `can_update_job` | Can update jobs |
| `can_add_note_job` | Can add a note to jobs |
| `view_users_schedule` | View member schedules |
| `view_organisationalunit` | View the organisational unit |
| `can_deliver_job` | Can deliver a job |

### Sales

Job viewing and creation with point-of-contact assignment.

| Permission | Description |
|---|---|
| `view_organisationalunit` | View the organisational unit |
| `can_view_jobs` | Can view jobs |
| `view_job_schedule` | View a job's schedule |
| `can_update_job` | Can update jobs |
| `can_add_note_job` | Can add a note to jobs |
| `view_users_schedule` | View member schedules |
| `can_add_job` | Can add jobs |
| `can_assign_poc_job` | Can assign a Point of Contact to jobs |
| `can_manage_framework_job` | Can assign a framework agreement to jobs |

### Service Delivery

Member management, support teams and leave oversight. Service Delivery **does not
schedule**: only the **Scheduler** and **Manager** roles hold `can_schedule_job`
(migration `0090` removed it from existing Service Delivery roles). SD members see a
read‑only scheduler.

| Permission | Description |
|---|---|
| `view_organisationalunit` | View the organisational unit |
| `can_view_jobs` | Can view jobs |
| `view_job_schedule` | View a job's schedule |
| `can_update_job` | Can update jobs |
| `can_add_note_job` | Can add a note to jobs |
| `view_users_schedule` | View member schedules |
| `can_refire_notifications_job` | Can refire notifications for jobs |
| `manage_members` | Assign members (also gates the job **support team**) |
| `can_approve_leave_requests` | Can approve leave requests |
| `can_view_all_leave_requests` | Can view all leave for members of the unit |

### Manager

Full unit management — the most privileged unit-level role. Includes scoping signoff, job lifecycle control, scheduling, and leave management.

| Permission | Description |
|---|---|
| `can_view_jobs` | Can view jobs |
| `view_job_schedule` | View a job's schedule |
| `can_update_job` | Can update jobs |
| `can_add_note_job` | Can add a note to jobs |
| `can_refire_notifications_job` | Can refire notifications for jobs |
| `view_users_schedule` | View member schedules |
| `view_organisationalunit` | View the organisational unit |
| `change_organisationalunit` | Change the organisational unit |
| `delete_organisationalunit` | Delete the organisational unit |
| `manage_members` | Assign members |
| `can_scope_jobs` | Can scope jobs |
| `can_assign_poc_job` | Can assign a Point of Contact to jobs |
| `can_manage_framework_job` | Can assign a framework agreement to jobs |
| `can_signoff_scopes` | Can signoff scopes |
| `can_signoff_own_scopes` | Can signoff own scopes |
| `can_add_job` | Can add jobs |
| `can_delete_job` | Can delete jobs |
| `can_add_phases` | Can add phases |
| `can_delete_phases` | Can delete phases |
| `can_schedule_job` | Can schedule phases |
| `can_approve_leave_requests` | Can approve leave requests |
| `can_view_all_leave_requests` | Can view all leave for members of the unit |

### TQA (Tech QA'er)

| Permission | Description |
|---|---|
| `can_tqa_jobs` | Can TQA jobs |

### PQA (Pres QA'er)

| Permission | Description |
|---|---|
| `can_pqa_jobs` | Can PQA jobs |

### Scoper

Can scope jobs and manage phases. Can sign off other people's scopes but **not** their own.

| Permission | Description |
|---|---|
| `can_scope_jobs` | Can scope jobs |
| `can_signoff_scopes` | Can signoff scopes |
| `can_add_phases` | Can add phases |
| `can_delete_phases` | Can delete phases |

### Super Scoper

Can scope jobs and sign off scopes — including their own. Does **not** have phase add/delete permissions (unlike Scoper).

| Permission | Description |
|---|---|
| `can_scope_jobs` | Can scope jobs |
| `can_signoff_scopes` | Can signoff scopes |
| `can_signoff_own_scopes` | Can signoff own scopes |

### Scheduler

Dedicated scheduling access without broader job management.

| Permission | Description |
|---|---|
| `can_schedule_job` | Can schedule phases |
| `view_job_schedule` | View a job's schedule |
| `view_users_schedule` | View member schedules |

---

## All Unit-Level Permissions

These custom permissions are defined on the `OrganisationalUnit` model's `Meta.permissions` and are assigned via Django Guardian.

### Job Management

| Codename | Description |
|---|---|
| `can_view_jobs` | Can view jobs |
| `can_add_job` | Can add jobs |
| `can_update_job` | Can update jobs |
| `can_delete_job` | Can delete jobs |
| `can_add_note_job` | Can add a note to jobs |
| `can_assign_poc_job` | Can assign a Point of Contact to jobs |
| `can_manage_framework_job` | Can manage framework agreements for jobs |
| `can_refire_notifications_job` | Can refire notifications for jobs |
| `can_deliver_job` | Can deliver a job |

### Phase Management

| Codename | Description |
|---|---|
| `can_add_phases` | Can add phases |
| `can_delete_phases` | Can delete phases |
| `can_schedule_job` | Can schedule phases |
| `view_job_schedule` | View a job's schedule |

### Scoping

| Codename | Description |
|---|---|
| `can_scope_jobs` | Can scope jobs |
| `can_signoff_scopes` | Can signoff scopes |
| `can_signoff_own_scopes` | Can signoff own scopes |

### Quality Assurance

| Codename | Description |
|---|---|
| `can_tqa_jobs` | Can perform Technical QA |
| `can_pqa_jobs` | Can perform Presentation QA |
| `can_deliver_jobs` | Legacy duplicate - unused; the dashboard delivery queue checks `can_deliver_job` |
| `can_conduct_review` | Can conduct reviews |
| `can_view_all_reviews` | Can view all reviews |

### Unit & Member Management

| Codename | Description |
|---|---|
| `manage_members` | Assign members to the unit |
| `view_users_schedule` | View member schedules |

### Leave Management

| Codename | Description |
|---|---|
| `can_view_all_leave_requests` | Can view all leave for members of the unit |
| `can_approve_leave_requests` | Can approve leave requests |

### Notification Pools

| Codename | Description |
|---|---|
| `notification_pool_scoping` | Scoping pool |
| `notification_pool_scheduling` | Scheduling pool |
| `notification_pool_tqa` | TQA pool |
| `notification_pool_pqa` | PQA pool |

---

## Object-Level Permissions

Certain models define additional permissions that are assigned directly to users for specific object instances via Django Guardian.

### Client

| Codename | Description | Assigned to |
|---|---|---|
| `assign_account_managers_client` | Assign Account Managers | Global roles: Admin, Service Delivery, Sales Manager |

Users designated as **Account Managers** on a client receive full control over that specific client object.

### Service

| Codename | Description | Assigned to |
|---|---|---|
| `assign_to_phase` | Assign service to a phase | (Used during phase setup) |
| `change_service` | Change service details | Service Owners (via Guardian) |
| `delete_service` | Delete service | Service Owners (via Guardian) |

When a user is set as the **owner** of a service, they are granted `change_service` and `delete_service` guardian permissions on that specific service instance.

### User

| Codename | Description |
|---|---|
| `manage_user` | Can manage the user |
| `manage_leave` | Manage leave |
| `impersonate_users` | Can impersonate other users (not checked - impersonation is superuser-only) |
| `manage_site_settings` | Can change site settings (also gates the site-data import on the Settings page) |
| `view_activity_logs` | Can review the activity logs |

### Access to all silos

`jobtracker.view_all_silos` lets someone see what people are working on in
every [silo](../user_guide/organisational_units/categories_and_silos.md). It
is **never part of a role** (global or unit): it's granted per user from
**Manage → Access to all silos**, by superusers or by user managers who hold
it themselves, and each change is a `SECURITY` audit event. It doesn't grant
access to any job.

### Impersonation

Impersonation ([django-impersonate](https://pypi.org/project/django-impersonate/))
is restricted to **superusers** (`IMPERSONATE = {"REQUIRE_SUPERUSER": True}` in
settings). Before this setting, the package default let any `is_staff` user
impersonate. Every impersonation start and stop is written to the Activity Log as
a `SECURITY` event (actor = the impersonator, target = the impersonated user).

---

## Job Guest Permissions

Members of a job's **team** get a limited set of permissions on that job without
holding a unit role. No guardian rows are involved: `job_permission_required_or_403`
and `JobPermissionRequiredMixin` compute this at request time via
`JobGuestPermissions.permits()` (`jobtracker/enums.py`).

The team (`Job.team()`) is anyone booked on the job, phase leads, report authors,
TQA/PQA reviewers, the creator, account managers, scopers and the scope signer.

| Permission | Granted to |
|---|---|
| `can_view_jobs` | Any team member |
| `view_job_schedule` | Any team member |
| `can_add_note_job` | Any team member |
| `can_update_job` | **Phase role holders only** - project lead, report author, TQA or PQA on one of the job's phases |

Being booked on a job, or having created it, doesn't grant edit rights:
`can_update_job` gates workflow transitions, field/role assignment, cloning,
links, billing codes and dates. Edit rights otherwise come from a unit role.

### Who can see a job: one rule

Every place that decides whether someone can see a job or its phases uses one
rule (`jobtracker/job_visibility.py`): the job and phase pages and schedules,
the job list, the job / phase pickers, site search and "go to ID", the API's
job and phase endpoints, service pages and notifications. A user sees a job
when they:

- are a superuser;
- hold `can_view_jobs` on the job's unit (a global grant doesn't count);
- were granted `view_job` on that job; or
- are on the job's team (above), as a guest.

Guests therefore find the job they're on in lists, pickers and search, not
just by following a link. Lists leave out deleted jobs, and the phases of
deleted jobs.

With the **Unit silos** setting on (see
[Categories & silos](../user_guide/organisational_units/categories_and_silos.md)),
two more rules apply:

- on a **restricted client**'s job, the unit role doesn't count unless the
  person is involved with the client (account manager, technical account
  manager, a direct client permission, or the team of one of its jobs). The
  job answers 404 for anyone else;
- a **guest** sees only the phases they're on. Job-level roles (creator,
  account managers, scopers, scope signer-off) see every phase.

**⋯ → Visibility** on a job or phase lists who can see it and why
(`policy.explain`), for superusers and the unit's member managers.

---

## Phase-Level Assignments

Phases do not define their own permissions model. Access is inherited from the parent job's organisational unit. However, phases track key stakeholder assignments:

| Field | Role |
|---|---|
| `project_lead` | Person leading the phase delivery |
| `report_author` | Person writing the report |
| `techqa_by` | Technical QA reviewer |
| `presqa_by` | Presentation QA reviewer |

These assignments drive workflow transitions (e.g. who can move a phase into TQA or PQA status) and notification routing.

---

## Job Support Team Roles

Jobs can have a support team with defined roles, stored in the `JobSupportTeamRole` model (`jobtracker/models/job.py`). These track allocation and billing but do not directly grant permissions.

Managing a job's support team (add, edit, mark used, delete, apply/change profile,
cash out) needs `manage_members` on the job's unit — **Service Delivery** and
**Manager** — not scheduling rights. Cashing out someone else's budget additionally
needs to be their manager or hold `can_view_loaded_costs`. Reversing a cash‑out is
open to schedulers, `manage_members` holders and unit finance.

| Constant | Value | Display Name |
|---|---|---|
| `OTHER` | 0 | Other |
| `COMMERCIAL` | 1 | Commercial |
| `QA` | 1 | QA |
| `SCOPE` | 2 | Scope |

!!! warning
    `COMMERCIAL` and `QA` share the same integer value (1) in `JobSupportRole`.

---

## Permission Synchronisation

### Global Roles

Global permissions are stored as standard Django Group permissions. Each global role maps to a Group with a configurable prefix (`GLOBAL_GROUP_PREFIX`). The `Group.sync_global_permissions()` method ensures group permissions match the `GlobalRoles.PERMISSIONS` definitions.

!!! warning "Applying changes to `GlobalRoles.PERMISSIONS` on an existing install"
    Editing `GlobalRoles.PERMISSIONS` in code is **not** enough on its own — the
    change only takes effect once `sync_global_permissions()` re-runs against the
    existing `Group` rows. The `post_migrate` seeder (`populate_groups`) only syncs
    groups it *creates*, so a redeploy will **not** re-sync groups that already
    exist. To apply immediately, run the **Admin menu → Sync global permissions**
    action (`admin_task_sync_global_permissions`); otherwise the daily
    `task_sync_global_permissions` cron (07:30) picks it up. Group members inherit
    the change on their next request — no per-user re-assignment is needed.

    When a permission change needs to land deterministically on deploy (rather
    than waiting for the cron), ship it with a data migration that re-runs
    `sync_global_permissions()` for the existing groups — as
    `chaotica_utils/migrations/0036_resync_global_role_permissions.py` does for
    the project-creation and report create/view grants (and `0040` for the
    corrected codenames below).

!!! warning "Codenames must exist - typos are dropped"
    Permission strings in `GlobalRoles.PERMISSIONS` / `UnitRoles.PERMISSIONS`
    must be `app_label.codename` of a real permission. An unknown one is skipped
    by the sync and logged as an error (it used to be skipped silently). The test
    `chaotica_utils/tests/test_role_codenames.py` fails CI on any unknown codename.
    It was added after three typos had been silently dropping grants:
    `view_users_qualifications` (all global roles), `chaotica_utils.manage_user`
    (Delivery Manager), and the Consultant delivery queue (`can_deliver_job`).

!!! note "Projects are gated site-wide, not per unit"
    Unlike jobs/phases (which are scoped per organisational unit via Guardian),
    `Project` access is governed by the standard Django model permissions
    (`view_project` / `add_project` / `change_project` / `delete_project`) granted
    through global roles. Every authenticated user with the `User` role can read
    **and create** all projects; Sales, Managers and Admins can additionally edit;
    Managers and Admins can delete. This deliberately generalised model reflects that projects
    (including those mirrored in from the RM pull sync) are less sensitive than
    job/phase delivery data. A user is *additionally* able to see any project they
    are scheduled on, regardless of role (`Project.objects.projects_for_user`).

### Unit Roles

Unit permissions use Django Guardian for object-level access. The `OrganisationalUnitRole` model stores a `ManyToManyField` to `Permission`, seeded from `UnitRoles.PERMISSIONS` via `sync_default_permissions()`.

!!! note "Roles are matched to their defaults by name, not pk"
    `sync_default_permissions()` (and the initial seeder in `jobtracker/apps.py`)
    identify a role's code definition by its **name**, then look up the permission
    set for the matching `UnitRoles` constant. Earlier versions matched on
    `role.pk == UnitRoles constant` and indexed `PERMISSIONS[pk-1]`, which silently
    assigned the *wrong* role's permissions whenever a role's database pk had
    drifted from its constant (e.g. the Scheduler role losing `can_schedule_job`).
    Name-based matching removes that coupling, so permission syncing is correct
    regardless of the roles' database pks. A role whose name isn't a known default
    (a custom role) is left untouched.

When a user's membership changes (join, leave, role change), `OrganisationalUnit.sync_permissions()`:

1. Collects the user's current guardian permissions on the unit
2. Computes expected permissions from all their assigned roles
3. Adds any missing permissions
4. Removes any revoked permissions

This ensures permissions always reflect the user's current roles.

**Leavers hold nothing.** Once a membership has a leave date, its roles grant
nothing on the unit: the sync removes the permissions, and the job forms
don't offer that unit when creating a job or changing a job's unit.

The sync runs however the change is made (the member pages, the API, the
shell or a data fix):

- adding, removing or clearing a member's roles (from either side of the
  relation) resyncs that member;
- deleting a membership outright revokes everything it granted;
- a full sync (`sync_permissions()` with no arguments, as the nightly job
  runs it) also revokes permissions on the unit held by anyone who no longer
  has a membership there;
- removing someone as a **lead** removes the management role that being a
  lead gave them, so it doesn't linger or come back if they rejoin. If they
  should stay a manager, give them the Manager role again after removing
  them as lead.

### Assigning Unit Roles (role ceiling)

Unit member management and framework assignment are **unit** permissions
only: no global role grants `manage_members` or `can_manage_framework_job`
(a global grant was ignored by most checks, so it's no longer handed out).
Assigning a framework agreement to a job needs `can_manage_framework_job` on
the job's unit (Sales and Manager roles). Changes to the default roles reach
existing installs with the daily role reset
(`task_sync_role_permissions_to_default`, 07:30).

Anyone with `manage_members` on a unit can assign roles there. However, a role
that carries a **privileged** unit permission can only be granted by someone who
holds that permission in the unit themselves (superusers are exempt). The
privileged permissions are `manage_members`, `change_organisationalunit`,
`delete_organisationalunit`, `can_view_loaded_costs`,
`can_approve_leave_requests`, `can_view_all_leave_requests` and `can_schedule_job`
(`OrganisationalUnit.PRIVILEGED_PERMS`).

For example, Service Delivery (which has `manage_members`) can assign Consultant or
QA roles but **not** Manager or **Scheduler** — otherwise SD could hand itself
scheduling rights. Managers and Schedulers can grant the Scheduler role.

Endpoints that aren't tied to one object (e.g. "create a slot") first check that
**any** of the user's current unit memberships grants the permission — not just the
first one — and then verify the specific unit, job or person being changed. A
site-wide (global) grant of a unit permission doesn't pass this check unless
the endpoint explicitly accepts global permissions. The rule applies to the role-edit
modal, single pre-load and CSV import. When editing a member, any roles they
already hold above the editor's ceiling are kept rather than stripped. Nobody
(except superusers) can edit their own unit roles or pre-load/import themselves.

### Deactivating and Re-enabling Accounts

Deactivating a user (`User.set_active_status(False)`, used by the user management
UI and `/api/v1/`) closes their team and unit memberships and **immediately**
revokes their unit permissions. Re-enabling the account does not restore them -
they have to be re-added to a unit. Both changes are recorded as `SECURITY`
audit events.

### Customising Role Permissions

!!! warning "Default roles are reset every day"
    The daily `task_sync_role_permissions_to_default` cron (07:30) resets every
    unit role whose **name** matches a `UnitRoles` default back to its code
    definition, then re-syncs every unit. Global role groups are likewise reset by
    `task_sync_global_permissions`. Manual edits to a default role's or global
    group's permissions are therefore **lost the next morning**. To change a
    default role, change `UnitRoles.PERMISSIONS` / `GlobalRoles.PERMISSIONS` in
    code. Roles with a custom (non-default) name are left untouched by the reset.
