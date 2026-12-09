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

A client can be marked **Restricted** in its Visibility card (client edit
page). Anyone editing a client can restrict it. Only people who can assign a
client's account managers (and superusers) can lift the restriction.

## Who wrote a schedule comment

Comments on someone's schedule record who wrote them and which unit's
scheduling rights they were written under. Writing a comment needs the right
to schedule that person.

## Switching it on

Siloing and restricted clients only take effect once the **Unit silos**
setting is on (see [Settings](../../administration/chaotica_settings.md)), so
categories can be set up first and switched on once they're right.
