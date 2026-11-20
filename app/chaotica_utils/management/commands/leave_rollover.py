from django.core.management.base import BaseCommand

from chaotica_utils.models import User
from chaotica_utils.utils.leave import roll_over_user


class Command(BaseCommand):
    help = (
        "Carry each active user's unused annual leave into their new leave year "
        "(capped by LEAVE_CARRY_OVER_MAX). Safe to run repeatedly: a user is "
        "rolled once per leave year. A user's first run only records that their "
        "existing (hand-entered) carry-over belongs to the current year."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show changes without saving.")
        parser.add_argument("--user", help="Only this user (email).")

    def handle(self, *args, **opts):
        users = User.objects.filter(is_active=True)
        if opts.get("user"):
            users = users.filter(email__iexact=opts["user"])
        rolled = 0
        for user in users.iterator():
            result = roll_over_user(user, dry_run=opts["dry_run"])
            if not result:
                continue
            old, new, year_start = result
            rolled += 1
            if opts["verbosity"] > 1 or opts["dry_run"]:
                self.stdout.write(f"{user.email}: {old} -> {new} (year from {year_start})")
            if old != new and not opts["dry_run"]:
                from chaotica_utils.audit import record_audit
                from chaotica_utils.models import AuditVerb, AuditCategory

                record_audit(
                    user,
                    AuditVerb.UPDATE,
                    message=f"Leave carried over into the year from {year_start}: {new} day(s)",
                    category=AuditCategory.WORKFLOW,
                    changes={"carry_over_leave": [str(old), str(new)]},
                )
        prefix = "Would roll" if opts["dry_run"] else "Rolled"
        self.stdout.write(self.style.SUCCESS(f"{prefix} {rolled} user(s)."))
