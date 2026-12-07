# Booking & Validation

When you create or edit a **delivery** slot, CHAOTICA runs a series of checks to prevent framework budget overruns, scheduling conflicts, and client‑onboarding gaps. This page covers those checks and the **overlap chooser** you get when a booking clashes with existing slots.

## How checks work

Each check returns one of:

- **Pass** — no issue, continue.
- **Hard block** — the slot can't be saved; you see an error you can only dismiss.
- **Bypassable warning** — you see a warning with a **Save anyway** option and an optional **Reason** box; choosing it re‑submits with `force` set to skip bypassable checks. Every override is recorded — the change gets a ⚠ in [History](history.md#overridden-warnings) (with your reason) and a warning entry in the Activity Log.

The non‑overlap checks run first (closed phase → framework → onboarding → phase scope). If they pass, overlaps are handled by the **chooser** described below.

```mermaid
flowchart TD
    A[Create / edit delivery slot] --> P{Phase or job closed?}
    P -->|Yes| P1[Hard block]
    P -->|No| B{Framework closed?}
    B -->|Yes| B1[Hard block]
    B -->|No| C{Over-allocation blocked?}
    C -->|Yes| C1[Hard block]
    C -->|No| D{Onboarding required & user not onboarded?}
    D -->|Yes| D1[Hard block]
    D -->|No| E{Over budget / stale onboarding / over phase-scope?}
    E -->|Yes, and not forced| E1[Bypassable warning → force to proceed]
    E -->|No / forced| F{Overlaps existing slots?}
    F -->|No| SAVE[Save slot]
    F -->|Yes| G[Overlap chooser:\nAround / Over / Destructive]
    G --> SAVE
```

## Non‑bypassable checks (hard blocks)

| Check | Trigger | Result |
|---|---|---|
| **Phase not bookable** | The phase isn't between **Pending Scheduling** and the end of QA (so Draft, Completed, Delivered, Cancelled, Postponed, Deleted and Archived are all out), or its job isn't active (Completed, Lost, Deleted or Archived) | No new bookings, and **existing bookings can't be moved, resized, reassigned, shifted, swapped or switched onsite/remote** — reopen the phase or job first. *Exception:* bookings already on a **Draft** phase can still be moved, resized and reassigned (see [Waiting for scope sign-off](#waiting-for-scope-sign-off)); only new bookings wait. The message says why (e.g. "It's Delivered. Reopen the phase to change its schedule."). Applies to the booking modal, batch booking, the scheduling assistant, drag/resize, the edit modal, the job/phase schedule tools and undo/revert. Such phases aren't offered in the booking modal's phase list. Deleting a booking is still allowed. |
| **Framework closed** | `framework.closed` | Can't schedule against a closed framework. |
| **Framework over‑allocated** | Booking pushes days above `total_days` **and** `allow_over_allocation` is off | Hard block with a budget breakdown (budget / allocated / this slot / would‑be total). |
| **Client onboarding required** | Client has `onboarding_required` and the user has **no** onboarding record for that client | The user must be onboarded first. |

### Locked bookings

*Locked* means **finished**: the phase is Completed, Delivered, Cancelled,
Postponed or Archived, or its job is Completed, Lost or Archived. On the
timeline those delivery bookings show a **lock icon** and diagonal stripes, can't be dragged or resized, and their
tooltip says why (e.g. *Locked: It's Delivered. Reopen the phase to change its
schedule.*). **Click** a locked booking to open a summary of what it is (job /
phase, dates and why it's locked) with an **Open phase** button to go and
unlock it.

The job/phase schedule tools (**Shift**, **Swap**, **Onsite/remote** and
**Move to another person**) show the same notice in their dialog. On a job
that's still active they change only the bookings on schedulable phases and
leave the rest alone; on a locked phase, or a Completed/closed job, they refuse
and explain how to unlock it. **Undo** is refused too if it would put back or
move a booking on a phase that has since been locked.

### Waiting for scope sign-off

Bookings on a **Draft** phase (the job is still being scoped) aren't locked —
they're pencilled in. They show an **hourglass** instead of a padlock, and
their tooltip says *Waiting for scope sign-off*. You can still drag, resize,
edit, reassign and delete them, and the job/phase schedule tools and undo
include them. **New** bookings on a Draft phase are refused until the scope is
signed off and the phase moves to Pending Scheduling.

Imports of historical bookings (Resource Manager, Smartsheets) and demo data
aren't subject to these rules; they're only stopped from adding bookings to
Cancelled, Postponed, Deleted or Archived phases, or Lost, Deleted or Archived
jobs.

## Bypassable warnings (force to proceed)

| Check | Trigger | Result |
|---|---|---|
| **Framework over‑budget** | Would exceed `total_days` but `allow_over_allocation` is on | Warning with budget breakdown; can force. |
| **Phase over‑scoped** | Booking this role's hours would exceed the phase's **scoped** hours for that delivery role | Warning; can force. |
| **Stale onboarding** | User is onboarded but the record is **stale** (past renewal) | Warning; can force. |
| **Overlap (edit / drag / resize)** | The changed slot now overlaps one of the person's other bookings that it didn't overlap before | Warning listing the bookings; can force. Overlapping **leave or unavailability** is a hard block instead. |

!!! note
    Multiple bypassable warnings can fire together (e.g. over‑budget *and* over‑scope); their messages are combined into one dialog.

## Overlap handling — the chooser

When a delivery booking (for a single person) overlaps existing slots in the range, CHAOTICA doesn't just block or double‑book — it asks how you want to proceed, showing a breakdown of what's in the way (leave/unavailable, other delivery, project, internal):

- **Book around** — skip the occupied days and book only the free working days, splitting the booking into multiple slots as needed. Weekends/holidays inside a run don't split it; a busy working day does.
- **Schedule over** — book one slot across the whole range on top of what's there (deliberate double‑booking).
- **Clear & book (destructive)** — delete the overlapping **delivery and project** work in the range, then book the whole range. **Leave, sick, bank holidays and other internal time are always kept** — the new booking sits on top of those. The cleared (and split) slots are recorded in the same change, so a single **Undo** brings them back. If any of that work is on a job you can't schedule (for example, the person is borrowed from another unit), *Clear & book* is refused — book around or over it instead.

*Schedule over* and *Clear & book* count as overriding the overlap warning: the optional reason box in the chooser is recorded with the change.

!!! warning "Leave / time off is read‑only"
    Annual‑leave, sick and bank‑holiday slots can't be moved or edited from the scheduler — the block isn't draggable and the backend refuses the change. Manage them via the leave request. (Destructive booking never deletes them either.)

## Booking for multiple people (batch)

When you book across several people at once (Select‑mode multi‑row), each person is evaluated individually:

- People with **no issues** are booked.
- People with a **hard block** (e.g. not onboarded, framework closed) are **skipped** and reported in the summary.
- If any have **bypassable** warnings, you're asked once to **confirm/force**; on confirm, all eligible people are booked and the summary reports how many were booked and how many skipped. People whose booking would overlap **leave or unavailability** stay skipped even when you force.
- If **nobody** can be booked (e.g. a single person who's on leave), you get the reason instead of an empty "saved".

## Budget calculations

Framework budget checks convert slot hours to days using the client's `hours_in_day`:

```
slot_days = round(slot_business_hours / client.hours_in_day, 1)
```

- New slot: `new_total = days_allocated + slot_days`
- Edited slot: `new_total = days_allocated - old_slot_days + new_slot_days`

See [Framework Agreements](../clients/framework_agreements.md) for the full budget model.

## Project & internal slots

- **Project** slots run overlap checks only (no framework/onboarding). An unavailable overlap is a hard block; a working overlap is a bypassable warning.
- **Internal** slots (training, leave, etc.) and **comments** run no logic checks.

## Related Topics

- [Scheduling Overview](overview.md) — the interface and how to book/edit
- [Scheduling Concepts](concepts.md) — scoped vs scheduled, delivery roles, confirmed/tentative
- [Framework Agreements](../clients/framework_agreements.md) — budget tracking and allocation controls
- [Managing Phases](../Jobs/phases/managing_phases.md) — phase scoping before scheduling
