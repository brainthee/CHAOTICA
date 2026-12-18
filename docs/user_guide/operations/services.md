# Services

**Operations → Services** lists the services the team delivers (e.g. *Network
Device Review*). Each service's page covers the skills and qualifications it
needs, who can deliver it, and its usage.

## Service categories

Services can be grouped into **categories** (e.g. *Application Security*,
*Incident Response*). Each service sits in **one** category, or none
(*Uncategorised*). Once any category exists:

- The **Services** page shows one section per category (in the category's
  **order**, then by name; Uncategorised last). Core services keep their ★.
- Service pickers group their options by category: the phase **Service**
  field, the job's **Indicative services**, and the scheduler's **Services**
  filter. Typing still searches across every category.
- The scheduler gains a **Service categories** filter (see
  [Filtering](../scheduling/filtering.md)).
- Org-unit and team **Stats** add a *By service category* breakdown under the
  service chart.
- Reporting has **Service Category** (phases) and **Indicative Service
  Categories** (jobs) fields, and the API exposes `category` on services (see
  [API v1](../../development/api_v1.md)).

**Add Category** (on the Services page) creates one; open a category from its
heading to see its services, owners and units, or to edit/delete it. On the
category form you can:

| Field | What it does |
| --- | --- |
| **Name / Description** | Shown as the section heading and intro. |
| **Services** | The services in this category. Adding one here moves it out of its old category; removing one makes it Uncategorised. Only services you can edit are offered (others in the category are left alone). You can also set a service's category on the service's own edit page. |
| **Colour / Icon** | Optional. Tick **Use a custom colour** to tint the category's badge and heading icon (any colour, black included); untick for the default styling. The icon is a Font Awesome class such as `fa-solid fa-fire-extinguisher`. |
| **Order** | Lower numbers are listed first. |
| **Owners** | People responsible for this group of services (informational). |
| **Offered by** | Optional. The org units that deliver this kind of work — see below. |

Deleting a category never deletes services; they become Uncategorised.

### Categories and org units

An org unit can **offer** categories (on the unit's edit page, *Service
categories offered*, or from the category's **Offered by** field). This is
optional, and does two things:

1. **Ordering (always):** on that unit's jobs, the unit's own categories are
   listed first in the phase **Service** picker and the job's **Indicative
   services** picker.
2. **Reservation (only if enabled):** with the
   **SERVICE_CATEGORY_RESTRICT_TO_UNITS** setting on (Settings → *Jobs &
   Phases* → *Service Categories*; **off by default**), a category offered by
   one or more units is **reserved to them**. A job can then only use services
   that are uncategorised, in a category its unit offers, or in a category no
   unit offers. A unit that offers nothing still sees everything nobody has
   claimed. Existing phases and jobs keep the service they already have.

For example, with the setting on and *Incident Response* offered by the IR
unit, only IR jobs can pick IR services; pentest units that haven't been set
up keep seeing all the other services.

## Phases tab

The **Phases** tab summarises the phases that use the service, then lists them.
Everything on the tab covers only phases on jobs **you can see**, so the counts
always match the lists.

**Summary cards:** total phases, Active, Upcoming, Completed, and total scoped
**days**, plus the **Top Clients** and **Top Units** by number of phases with
their delivery days. Effort is shown in days (at the default day length); hover
a figure to see the hours.

Each list shows the phase's **full ID** (e.g. *5557-4*), its client, lead,
author, dates, **scoped days** (hover for hours; the column sorts by hours) and
status.

**Phase lists**, one per pill:

| Pill | Phase statuses |
| --- | --- |
| **Active** | In Progress through Author Pres Updates (testing, Tech QA and Pres QA) |
| **Upcoming** | Pending Scheduling through Ready to Begin (scheduled or planned, not started) |
| **Completed** | Completed, Delivered, Archived |
| **All** | Every phase, including Draft, Cancelled, Postponed and Deleted |

The three groups don't overlap, and cancelled, postponed and deleted phases only
appear under **All**. Each list loads the first time you open its pill. The
figures are cached for up to 10 minutes but refresh as soon as a phase changes.
