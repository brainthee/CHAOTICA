# Managing Leave

CHAOTICA tracks annual leave so schedulers and managers can see who's available. You request leave, your manager approves it, and approved leave appears on the schedule.

!!! note "Internal Use Only"
    Leave tracking in CHAOTICA is for planning. It doesn't replace your organisation's HR processes.

## Your leave balance

Open **My Leave** from your user menu (top right). The balance card shows the current **leave year** (it runs from your renewal date, set on your profile, to the day before the next one) and:

| Line | Meaning |
|---|---|
| **Entitlement** | Your contracted days for the year. |
| **Carried over** | Unused days brought in from last year (see [Carry-over](#carry-over)). |
| **Taken** | Approved leave on days before today. |
| **Booked** | Approved leave from today on. |
| **Awaiting approval** | Requests not decided yet (only until their dates have passed). |

The big number is **days left** (entitlement + carried over − taken − booked). Underneath, it tells you what you'd have left if everything awaiting approval were approved. The bar shows used (blue) and awaiting (amber).

Leave is counted in **working days**: days your unit doesn't work (set in the unit's business hours, usually Saturday and Sunday) and **public holidays** aren't counted. The public holidays are the ones recorded under **Manage Holidays** for the person's country (set on their profile), plus any recorded for everyone. Regions aren't applied, so only record the days that should apply to everyone in that country. Balances are worked out live, so adding a holiday gives the day back on any leave already booked over it. Leave you're on right now counts its days before today as taken and the rest as booked, and leave that crosses into the next leave year counts each part against its own year.

!!! tip "Adding a country's public holidays"
    On **Manage Holidays**, **Auto-add Holidays** asks for a country and then shows a preview of its public holidays for this year and next. National holidays are ticked and regional ones (e.g. Scotland only) are not, because a holiday applies to everyone in the country. Ones already recorded are greyed out. Only the holidays you tick are added. The date column on the list sorts by date.

The page also tells you **who your requests go to**, lists what's **coming up** (awaiting and approved), and your **history** with who decided each request.

## Requesting leave

1. On **My leave**, click **Request leave**. Your balance is shown in a slim bar at the top.
2. In **Days off**, pick your dates on the calendar: click your first and last day off. For a single day, click it twice. Days your unit doesn't work are greyed out, public holidays have an amber dot, and days you've already booked (approved or awaiting) are hatched; hover a day for details.
    - **One day:** choose **Full day**, **Morning only** or **Afternoon only**.
    - **Several days:** half days only apply at the ends — choose **Afternoon only** for your first day and/or **Morning only** for your last day.
3. Optionally add a **note for your approver**.
4. Check the **Summary** beside the form. It updates as you go and shows:
    - how many working days the request uses, and your available days after it;
    - a **day-by-day** list of every date in the request: whether it counts as a full day, morning or afternoon, or is skipped (weekend or public holiday, named), and any **work you're scheduled on** that day — so you can check the count yourself;
    - who it will go to;
    - anything worth knowing: dates in the past, short notice, not enough days left, or clashes with scheduled work.

    If a public holiday is missing from the list, ask whoever manages holidays to add it.
5. Click **Send request**. If there are warnings, you'll be asked to tick **I understand** first.

You can't request dates that overlap leave you already have (unless that leave was declined or cancelled), or a range with no working days. If your organisation enforces leave limits, you can't request more than you have available.

### Withdrawing or cancelling

From **Coming up**, use **Withdraw** on a request that hasn't been decided, or **Cancel** on approved leave that hasn't started. The days go back into your balance and your schedule updates straight away. Leave that has started can't be cancelled here — speak to your manager.

## Who approves a request

A request goes to, and can be approved by, the person's **manager** and **acting manager** (if their accounts are active).

If someone has **no active manager**, the request goes to a small group instead:

1. the **lead(s)** of their unit; or, if the unit has no lead,
2. people holding the unit's **Manager** role; or, if there are none,
3. the **fallback approver** set in **Settings → Leave**.

Whoever the request goes to can approve or decline it from **Manage leave**, even without the unit permission below.

Anyone holding *Can approve leave requests* in the person's unit (by default the unit's **Manager** and **Service Delivery** roles) can approve it from **Manage leave**, under *Others in your units*; they just aren't notified. **Nobody can approve their own leave.**

If nobody would be notified, the requester is warned on **My leave** and on the request form. The fix is to set their manager.

When someone's manager or acting manager changes, or a manager is deactivated or reactivated, their open requests move to the new approvers straight away: the new approvers can decide them and will get later updates about them. They aren't sent a fresh "leave requested" notification for requests made before the change, so it's worth telling them.

People can't set their own manager, acting manager or leave allowance; their manager or an admin does, on the profile's edit page or in bulk with **Users → Import Managers** (see [User Management](../team/user_management.md#setting-managers-in-bulk)).

## Approving and declining (managers)

Open **Operations → People & Teams → Manage Leave** (or **Review** on the dashboard's team-leave tab).

- **Awaiting your decision** lists the requests you can decide, soonest first, in two groups:
    - **Your reports** — people you manage or acting-manage;
    - **Others in your units** — anyone in a unit where you hold *Can approve leave requests* (the unit **Manager** role has it). Each shows which unit gives you the say and who their own manager is; you and their manager can both decide it.

    Each request shows the dates, working days and any note; the person's **balance after** it; **scheduled work** it clashes with; and who else is **also off**.

    Click **Approve**, or **Decline…** and optionally give a reason (it's shown to the requester).
- **Off in the next 4 weeks** shows approved leave coming up.
- **Awaiting someone else** shows requests you can see that are with another approver.
- **All requests** is the full list (upcoming plus recent history), with **View** for details.

Approving creates the leave on the person's schedule. A declined request can be **approved instead** later if you change your mind, until its dates start (the requester is told). It's checked again first: if the person has since booked those dates or no longer has enough leave (where limits are enforced), you're told why it can't be approved. Approved leave can only be cancelled by the requester.

People who can view a unit's leave but not approve it can open the details read-only.

## Carry-over

Each person's **Carried over** days for a leave year are their **unused days** from the previous year, up to the **maximum carry-over** setting. CHAOTICA works this out live from their leave records, so it's right from the first day of the new year, and if last year's leave changes later (a late approval or cancellation), this year's carry-over follows.

- **Leave Carried Over** on a profile is the *opening* figure: it applies to the leave year shown next to it (**Carry-over Leave Year**). Each year after that is worked out automatically.
- Changing **Leave Carried Over** or the **Leave Renewal Date** makes the figure apply to the person's current leave year.
- A figure that has never been tied to a year is tied to the current year overnight, so it isn't counted again every year.
- With automatic rollover turned off, the hand-entered figure is used as-is every year.

## Leave from Resource Manager

For people whose schedule comes from Resource Manager (RM), such as the Iberia team, RM is the source of truth. Their leave is imported from RM and shows a **Managed in RM** badge:

- It can't be cancelled or edited in CHAOTICA. Change or cancel it in RM.
- If RM changes the dates or the leave type, the next sync updates the same request rather than adding another. If it's removed from RM, it's removed here.

## Settings

Admins set these under **Settings → Leave**:

| Setting | What it does |
|---|---|
| Days notice | Requests with less notice are flagged as short notice. |
| History months | How far back **Manage leave** shows past requests. |
| Enforce limit | Stop requests that need more days than the person has available (otherwise they're warned). |
| Automatic rollover | Carry unused leave into each new leave year. |
| Maximum carry-over | Most days carried over. `0` = none, `-1` = no limit. |
| Fallback approver | Email of the person who gets requests when someone has no manager, unit lead or unit Manager. |

To see everyone's current carry-over: `python manage.py leave_rollover --dry-run --show`.

## Related Topics

- [User Management](../team/user_management.md) - Managers and leave allowances
- [Scheduling](../scheduling/overview.md) - How leave appears on the schedule
- [Notifications](../notifications/overview.md) - Leave notification rules
