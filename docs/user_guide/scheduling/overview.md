# Scheduling Overview

The scheduler is the central tool for allocating team members to jobs, phases, projects, and internal activities. It presents a **timeline** where each row is a team member and their bookings appear as blocks across the dates they're working.

CHAOTICA's scheduler is built on [vis-timeline](https://visjs.github.io/vis-timeline/) — a single, continuously-scrolling, zoomable timeline (there is no longer a paged month/week calendar). Work is booked **by the day**, so bookings render as whole‑day blocks even though the underlying times follow each person's working hours.

## Where the scheduler appears

| Surface | URL | What it shows | Who can open it |
|---|---|---|---|
| **Global scheduler** | `/scheduler/` | Everyone (filterable) across the org | Any signed‑in user |
| **Job schedule** | `Job → Schedule` | The job's team, all its phases | Users with `view_job_schedule` on the job |
| **Phase schedule** | `Phase → Schedule` | The phase's team only | Users with `view_job_schedule` on the job |
| **Read‑only tab** | `Job`/`Phase` detail → *Schedule* tab | An embedded, read‑only timeline | Users with `view_job_schedule` |

Viewing a schedule and **editing** it are separate rights:

| Action | Required permission |
|---|---|
| View the global scheduler | Any authenticated user |
| View a job/phase schedule | `jobtracker.view_job_schedule` (on the job) |
| Create / edit / delete / move slots | `jobtracker.can_schedule_job` (on the relevant **organisational unit**) — held by the **Scheduler** and **Manager** roles |

Only **Schedulers** and **Managers** schedule. Everyone else — including **Service Delivery** — gets a **read‑only** timeline: no Pan/Select tools, no right‑click booking, no drag, and no schedule tools in the side panel. The backend refuses the change too. (Service Delivery still manage a job's **support team**; see [Permissions](../../administration/permissions.md).)

!!! note "Job/phase views show the *full* schedule"
    On a job or phase schedule, each person's **other** commitments (other jobs, leave, internal time) are still shown — just **faded** — so an empty gap can be trusted as genuinely free. Only the current job/phase's work is shown in full colour.

## Reading the timeline

**Resource rows** — each row header shows the person's name, job level, a **utilisation %** badge (red ≥ 90%, green ≥ 70%, amber ≥ 40%), and, on job/phase schedules, small **role tags** (Account Manager, Lead, Author, Tech QA, Pres QA, …) so you can see who's doing what.

**Blocks** are colour‑coded (a legend sits in the toolbar):

- **Confirmed** vs **Tentative** delivery work (a phase is *confirmed* once its status reaches *Scheduled – Confirmed*; before that its bookings show tentative).
- **Project** and **Internal** time have their own colours; **onsite** delivery is shaded differently to remote.
- **Weekends and holidays** are lightly shaded; the current day is highlighted.
- **Faded** blocks are out‑of‑scope context on a job/phase view (see the note above) and can't be edited from there.
- **Busy** / **Unavailable** grey blocks are someone's time you aren't allowed to see the details of — for example, what a person borrowed from another unit is doing for that unit. You see *that* they're booked (so gaps can be trusted), not what on. The same applies in clash warnings, the change history, live updates, a team's debrief, a person's profile schedule, the schedule exports and the API. You see the details when the booking is yours, when you can open the job it's on, or when you can view that person's schedule — unless the work is in another [silo](../organisational_units/categories_and_silos.md), when it's Busy too.

## Getting around

- **Scroll** moves the resource list up/down; **Ctrl/⌘ + scroll** (or pinch) zooms in/out smoothly. The time axis re‑scales itself day → week → month → year. At week scale and wider the per‑block labels drop away so bookings keep their true width — the picture stays faithful when you zoom out.
- **Zoom** buttons and quick‑zoom presets (2w / 2m / 6m / 1y) are in the toolbar.
- **Today** re‑centres on the current week; **Fit** zooms to the *actual data* (the earliest→latest booking in scope), so repeatedly pressing Fit is stable rather than creeping outward.
- **Pan / Select** mode toggle: *Pan* (default) drags the timeline; *Select* lets you drag a box across rows and dates to act on several people at once (see below).
- **Other slots** toggle: show or hide the faded slots that aren't highlighted. On a job/phase view these are commitments outside this job/phase (your choice is remembered per browser). On the main scheduler the toggle appears while a **Jobs**, **Phases**, **Clients**, **Projects** or **Service categories** filter is set: everything that doesn't match — other clients' work, unselected projects, internal time and leave — is faded, and the toggle hides it for a clean view (it always starts with everything visible). Whenever slots are hidden a **warning banner** says how many, with a one-click **Show all slots**. Hidden bookings still count: those days are **never shaded as available**, so a person never looks free when they aren't.

## Booking work

**Right‑click** a resource row (on empty space) to open the booking menu:

- **Assign phase** — book delivery work against a job's phase (the main booking action).
- **Assign project** — book time on an internal project.
- **Assign internal** — book internal/non‑delivery time (training, self‑learning, etc.).
- **Add comment** — drop a text note on someone's row.
- **Clear range** — remove that person's slots across the dragged range.

Pick the dates by right‑clicking a single day, or in **Select** mode drag across the days you want first.

### Booking for several people at once

Switch to **Select** mode and drag a box across **multiple rows and a date range**. The booking menu then applies to everyone selected:

- **Assign phase/project/internal / Add comment** create a slot for each person (one modal, one confirmation). Anyone who's blocked (e.g. not onboarded) is skipped and reported; bypassable warnings can be forced for all at once.
- **Clear range** clears the range for every selected person.

### Slot types

| Type | Purpose | Notes |
|---|---|---|
| **Delivery (phase)** | Client work against a phase + a **delivery role** (Delivery, Reporting, Management, QA, Oversight, Debrief, Contingency, Shadow, Other) | Full validation (framework, onboarding, scope, overlaps). Counts toward the framework budget. |
| **Project** | Internal‑project time | Overlap checks only. |
| **Internal** | Training, self‑learning, conferences, leave, sick, etc. | No framework/onboarding checks. |
| **Comment** | A text annotation | No validation; doesn't count toward utilisation. |

See [Booking & Validation](validation.md) for exactly which checks run and how the overlap chooser works.

## Editing and moving

- **Double‑click** a block to open its edit modal. Blocks you can't edit here (locked, RM‑managed, leave, or faded out‑of‑scope context) open a read‑only summary on **click** instead — what it is, its dates, why it can't be changed, and a link to the phase.
- **Drag** a block to move its dates and/or drop it on a different person's row — both happen in one action; the destination person's working hours are applied automatically.
- **Resize** a block to lengthen/shorten it.

Edits, drags and resizes run the **same overlap check as booking**: landing on someone's existing booking asks you to confirm (**Save anyway**, with an optional reason); landing on their leave or unavailability is refused. Only *new* overlaps warn — nudging a slot that was already double‑booked doesn't ask again.

!!! warning "Leave and time off are read‑only here"
    Annual leave, sick and bank‑holiday slots **cannot be moved or edited from the scheduler** — the block isn't draggable and the backend refuses the change. Manage those through the leave request (see [Managing Leave](../operations/managing_leave.md)).

!!! info "Managed in RM"
    For people whose schedule comes from Resource Manager (RM), imported bookings and leave carry an **RM** badge and a lock. RM is the source of truth for them, so they can't be edited, moved or deleted here (the backend refuses it with "Managed in RM — change it there"). Change them in RM; the next sync updates CHAOTICA.

!!! info "Phase dates follow the schedule"
    A phase's start, Tech QA, Pres QA and delivery dates are worked out from its delivery and reporting slots. They update whenever a slot is booked, moved or **deleted** (including clearing a range or a job/phase schedule). After a delete, a message lists each phase whose dates changed, e.g. *5557-4: Tech QA Fri 9 Jan 2026 → Wed 7 Jan 2026*. Dates someone has set by hand on the phase aren't overridden.

## Clearing a range

The right‑click **Clear range** removes **whole days** from the selected people's schedules: the days you selected, in each person's own timezone. Before anything changes, the confirmation lists every booking and comment it affects and **exactly what each becomes**:

- A booking inside the range is removed.
- A booking that runs past the range is **trimmed**, not deleted. The piece before ends at the close of the person's last working day before the range, and the piece after starts on their next working day, so leftover pieces never start or end on a weekend or public holiday. Pieces shorter than 15 minutes are dropped. A leftover piece with no working time in it (the Saturday of a booking running Monday to Saturday when you clear Monday to Friday) is kept as it was, since it's outside the days you cleared. Times are shown in each person's own timezone, which is named when it isn't yours.
- If a booking changes between opening the confirmation and confirming (or the confirmation is sent twice), it's left alone and you're told how many were cleared.
- On a job or phase schedule page only that job's or phase's bookings are cleared (trimmed the same way) and comments are left alone.

These are always **kept**, and the confirmation says how many:

- **Leave**: change it through its leave request. Leave can't be deleted from the scheduler at all, because that would delete the leave request too.
- Slots managed in RM.
- Bookings on **finished or closed phases** (Completed, Delivered, Cancelled…, or on a closed job).
- Bookings on work you can't schedule (another unit's job someone is borrowed for). With unit silos on, so are comments written under another silo: they aren't listed, only counted ("comments from another team will be kept").

Slots and comments for someone in no unit, or on a project with no unit, need a site-wide scheduler. A clear is one entry in the schedule history, and **Undo** puts everything back as it was. Phase dates are recalculated afterwards (see above). The sidebar **Clear** tool on job/phase pages (all / a specific user / a specific role) still removes whole bookings.

## Tidying up a range

The right‑click **Tidy up range** cleans up the selected people's bookings over the selected days. It splits each booking so it doesn't cover:

- days the person doesn't work: weekends, or whatever days their unit doesn't work;
- public holidays (their country's, plus global ones);
- time they're on **leave** or otherwise unavailable (any non-working slot, including half days).

For example, a booking from Monday to the following Friday becomes two bookings, Monday–Friday and Monday–Friday. A booking with a day's leave in the middle is split either side of it, and one with a morning off resumes at lunchtime. Leftover pieces keep to working hours, and only the days in the range are changed.

The confirmation shows exactly what each booking becomes before anything changes, or says there's nothing to tidy. Leave itself, RM-managed slots, bookings on finished or closed phases, and bookings on work you can't schedule are never changed. On a job or phase schedule page only that job's or phase's bookings are tidied. It is one entry in the schedule history, so **Undo** puts it all back, and phase dates are recalculated afterwards.

## Management tools (job & phase schedules)

The **Edit Schedule** page for a job or phase has a **Tools** dropdown in the sidebar for bulk operations across the whole schedule (they act on the whole job, or just the phase when opened from a phase schedule):

- **Shift schedule** — move *every* slot, keeping **each slot's length and the spacing between them**. Handy when a whole engagement slips. Two modes:
    - **By a number of days** — earlier or later by that many *calendar* days (weekends and holidays count).
    - **To a new start date** — the earliest slot moves to the chosen date and the rest follow, with offsets and lengths counted in **working days**: each person's weekends and holidays (their country's, plus global ones) are skipped, so a Friday + Monday pair stays one working day apart. If the date isn't a working day for someone, their work starts on their next working day; each slot keeps its start and end times. Landing on existing bookings asks you to confirm (recorded as an override); landing on leave is refused. One **Undo** puts everything back.

    Tick *"Only shift slots starting today or later"* to leave already‑completed work where it is. Slots on finished (locked) phases are left alone.
- **Reassign person** — move all of one person's slots to another person (onboarding is re‑checked for the destination).
- **Swap two people** — the two selected people trade all their slots.
- **Set onsite / remote** — bulk‑set the onsite/remote flag on delivery slots, optionally limited to one person.

Each tool shows a confirmation of what changed. Apart from *move to a start date*, bulk changes don't run the per‑slot overlap checks, so glance over the timeline afterwards.

## Resizing the layout

Three parts of the scheduler can be resized by dragging; sizes are remembered per browser:

- **Name column** — drag the right edge of the people column (140–480 px).
- **Side panel** (job & phase schedule pages) — drag the divider between the timeline and the tools panel, or use its **chevron** to collapse/expand the panel. On small screens the panel stacks below the timeline instead.
- **Embedded timelines** (the *Schedule* tab on job, phase and project pages) — drag the bar under the timeline to make it taller or shorter.

## Change history, undo & live updates

Every change is recorded and reversible. The toolbar's **History** button lists recent
changes for the current scope and lets you **revert** them (your own always; anyone's
with the *Can revert any schedule change* permission). **Ctrl/⌘ + Z** undoes your own
last change. And when you change the schedule, other people viewing the same job, phase
or the global board see it update **live** — no reload needed. See
[History, Undo & Live Updates](history.md).

## Exporting the schedule

One person's schedule can also be exported from their **profile** — see [User Management](../team/user_management.md#exporting-someones-schedule).

The **Schedule** tab on a job or phase has an **Export XLSX** button that downloads a themed, client‑ready Excel workbook — handy for sharing a plan with a client or working offline.

- **Overview** sheet — a cover page with the title, key stats (client, job/phase, service, status, dates, lead, author, scoped days, reports, onsite) and a **colour key**.
- **Schedule** sheet — a grid of **Resources** (rows) against a **continuous run of dates** (columns, no missing days). Each booked cell names the phase (with its ID, e.g. *5557‑4: Azure Cloud Config (Delivery)*) and the **delivery type**, shaded in the **same colours as the on‑screen scheduler** (confirmed vs tentative, onsite vs remote). Days a resource can't take new work are marked **Unavailable** — this covers **non‑working days** (weekends and bank holidays, per the org's working‑days calendar and each person's country) as well as days they're already committed elsewhere. A blank cell can therefore be trusted as genuinely free — clients won't mistake weekends or other commitments for spare capacity. What that other work is (other clients, projects, leave) is never named.
- **Phase Summary** sheet — one row per phase with its ID, its **Job**, the full effort breakdown **in days** (Delivery, Reporting, Mgmt, QA, Oversight, Debrief, Contingency, Other — converted using the job's hours‑per‑day) and the assigned Lead and Author.

The three export flavours (phase, job and client) all produce the **same layout** — only the scope of what's included differs.

A **client‑level** export is also available (`Client → Schedule Export`): a small dialog lets you pick a **date range** and, optionally, a single **framework agreement** to scope which jobs are included. The Overview records the client, chosen range and framework.

### Exporting the main scheduler

The global **Scheduler** page has an **Export** button in its toolbar. It downloads exactly what you're looking at: the **current filters** (resources, org units, skills, jobs/phases, ordering…) across the **date range the scheduler has loaded** — the visible window plus the buffer either side that's fetched for smooth scrolling (roughly three times the visible span). Zoom or pan first to change the range; exports are capped at 1,200 days.

Unlike the client‑ready exports above, this one is **internal** — nothing is masked, so only share it with people who can already see these schedules:

- **Overview** — date range, a readable list of the filters applied, resource count, who generated it and when, plus a colour key.
- **Schedule** — every filtered resource in the **same order as on screen** (including people with nothing booked), with org unit, job level, availability and utilisation, against a continuous run of dates. Cells carry the slot title as shown on the scheduler (delivery with its role, internal projects, leave type, other internal time) in the scheduler's colours; **tentative** work has a dashed border. Public holidays are named, non‑working days are lightly shaded, and when you've filtered by jobs/phases/clients/projects, slots outside them are greyed (as they're faded on screen). If you've hidden **Other slots**, the export is the clean view too: unhighlighted slots are left out of the grid and Bookings, the days they cover are marked **Unavailable** (never blank), and the Overview carries a prominent warning with the number hidden. **Comments** appear as Excel cell notes.
- **Bookings** — one row per slot (resource, type, title, client, job, phase/project, role, confirmed/tentative, onsite, start, end) with an autofilter — handy for pivots.
- **Resources** — one row per person with email, org unit, job level, roles, availability and utilisation for the exported range.

## Related Topics

- [Scheduling Concepts](concepts.md) — slots, delivery roles, scoped vs scheduled, confirmed/tentative, hours‑per‑day
- [Scheduling Assistant](assistant.md) — suggested people ranked by skill, availability, onboarding, qualifications & history
- [Booking & Validation](validation.md) — logic checks and the around/over/destructive overlap chooser
- [Filtering](filtering.md) — controlling which resources and slots are shown
- [Sidebar Widgets](widgets.md) — utilisation, team allocation and phase‑status panels on job/phase pages
- [History, Undo & Live Updates](history.md) — the change log, reverting, Ctrl/⌘+Z, and live delta updates
- [Calendar Feeds](calendar_feeds.md) — subscribing to your schedule in Outlook/Google/etc.
- [Framework Agreements](../clients/framework_agreements.md) — the budget that drives scheduling checks
