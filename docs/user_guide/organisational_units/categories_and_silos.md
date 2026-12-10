# Unit categories and silos

Units can be grouped into **categories** (for example *Incident Response* and
*Pentest*). A category can be **siloed**, so that what its people are working
on stays inside the category while everyone can still see that the units
exist and who is in them.

## Categories

**Operations → Organisational Units** lists units grouped by category, with
uncategorised units last. Click a category's name to open its page, which
lists its units and what its visibility settings mean for them.

People with the unit-category permissions (the global **Admin** role) see
**New category** on the unit list, and **Edit** / **Delete** on a category's
page. Deleting a category doesn't delete its units: they become uncategorised
and lose the settings they inherited from it.

A category has:

| Setting | Meaning |
|---|---|
| **Name**, **Description**, **Order** | How it's listed (lower order first). |
| **Is siloed** | Work booked in the category's units is shown only to people in the category, and to the few people allowed to see all silos. Everyone else sees it as **Busy**. |
| **Share schedules across the category** | People who can see member schedules in one of the category's units see the schedules of all its units. |

## What a silo does

With the **Unit silos** setting on:

- **Bookings.** A booking on a job (or project) in a siloed category's unit
  shows what it is only to people in the category. Everyone else who can see
  the person's schedule sees a grey **Busy** block for the same time. This
  works both ways: people in a silo see work outside it as Busy too. You
  always see your own bookings, and anyone who can open the job sees what
  its bookings are.
- **Everywhere.** The same rule applies to the scheduler, job, phase and
  project schedules, live updates, the change history, clash warnings, a
  team's debrief, profile schedules, the schedule exports and the API.
  Scheduler filters (client, job, project, service category) treat a Busy
  block as "other commitments", whatever it is, and a client filter narrows
  people only by jobs whose schedule you may see, never another silo's (or a
  hidden restricted client's), so a filter can't tell you what a Busy block is
  or who worked for a client in another silo. Another silo's
  projects aren't listed or opened either.
- **Open schedulers** pick up a change in what you may see (a silo switched
  on, access to all silos granted or revoked, losing a job) within a minute
  of the next live update; a job or phase board you've lost access to closes.
- **Leave and internal time** aren't siloed. Leave still shows as
  *Unavailable* wherever the person's schedule is visible.
- **Comments** follow the unit whose scheduling rights they were written
  under. Comments in another silo are left out (not shown as Busy), can't
  be opened, moved or deleted, and **Clear range** leaves them in place.
  Older comments with no unit follow the person's silo.
- **People.** Who appears on a scheduler doesn't change: units and their
  members are visible to everyone. With **Share schedules across the
  category** on, people who can see member schedules in one of the
  category's units see the people of all its sharing units.
- **Restricted clients.** Bookings on a restricted client's jobs show what
  they are only to people who can open the job (and superusers). Being in the
  silo, or having access to all silos, isn't enough.

People in two units hold both units' silos.

## A unit's visibility

A unit's edit page has a **Visibility** card with its **Category** and two
settings, **Siloed** and **Share schedules across the category**. Each one is
*Inherit from category* (the default), *On* or *Off*. The card shows the
result for the unit.

Only people who can change unit categories can change these three fields. A
unit's own Manager can't take their unit out of a silo.

## Access to all silos

A few people (for example a head of operations) may need to see what everyone
is working on, in every silo. That's the **Can see work across all silos**
permission (`jobtracker.view_all_silos`). It's granted to one person at a
time, from **Manage → Access to all silos** in the user's menu, and is never
part of a role. Superusers can grant it; so can user managers who hold it
themselves. Every change is recorded in the security audit log.

It only affects what bookings show. It doesn't open any job pages: those
still follow the person's unit roles.

## Restricted clients

A client can be marked **Restricted client** in its Visibility card (client
edit page). Anyone editing a client can restrict it, as long as they're one of
its (tech) account managers or otherwise involved with it (so they don't lose
it the moment they save). Only people who can assign a client's account
managers (and superusers) can lift the restriction. A restricted client shows a
**Restricted client** badge on its page and a lock in the client list. (This
is not a job's *Restricted* protective marking.)

With the **Unit silos** setting on, a restricted client exists only for the
people **involved** with it:

- its account managers and technical account managers;
- anyone on the team of one of its jobs (booked on it, a phase role, a
  scoper, the scope signer-off, the creator, the job's account manager or
  deputy);
- anyone given access to that client directly; and
- superusers.

Nothing else counts: not membership of the job's unit, and not access to all
silos. Everyone else gets **Page not found** for the client and its jobs, and
won't find them in lists, pickers, the scheduler filter, search, billing
codes, projects, reports, the unit board and jobs tab, dashboard queues and
alarms, the API or notifications. Bookings on its jobs and projects show as
Busy, except to people involved with the client (for a project, which has
no job to open, involvement is what clears it). Merging a restricted client
into another client keeps the merged client restricted. The client name
uniqueness check still applies, so creating a client with a restricted
client's exact name is refused.

## Guests see their own phases

Someone borrowed onto another unit's job (booked on one of its phases, or a
lead / author / QA there) is a **guest**. With the **Unit silos** setting
on, a guest sees the job and the phases they're on. The job's other phases
are listed as *Not shared with you*, their pages are refused, and bookings on
them show as Busy. The job-wide schedule views (the job's Schedule tab, its
team and utilisation breakdowns and the schedule export) cover every phase,
so a guest uses their phase's schedule instead. Likewise a guest with a role
on their phase edits that phase, not the job: editing or cloning the job,
**Add Phase** and the bulk phase actions are for people who see the whole job
(and are hidden from guests). People with a job-level role (creator, account manager or
deputy, scoper, scope signer-off) see every phase.

## Visibility page

**⋯ → Visibility** on a job or phase lists exactly who can open it, and who
sees what its bookings are without opening it, each with the reason (for
example *Consultant in Bravo*, *Guest (booked on phase 2502-1)*, *Sees Sam's
schedule (member schedules in Alpha)*). It's worked out from the same rules
the app enforces, so it doubles as an audit. Superusers and the job's unit
managers (`manage_members`) can open it.

## Who wrote a schedule comment

Comments on someone's schedule record who wrote them and which unit's
scheduling rights they were written under. Writing a comment needs the right
to schedule that person.

## Switching it on

Siloing and restricted clients only take effect once the **Unit silos**
setting is on (see [Settings](../../administration/chaotica_settings.md)), so
categories can be set up first and switched on once they're right.
