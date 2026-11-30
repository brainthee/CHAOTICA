import logging

from django.core.management.base import BaseCommand

from chaotica_utils.models import User
from chaotica_utils.utils.leave import leave_balance, record_opening_year

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Pin each active user's hand-entered carry-over to their current leave "
        "year if it isn't pinned yet. Later years' carry-over is worked out live "
        "from unused leave (see utils.leave.carry_over_for_year), so nothing is "
        "rewritten. Safe to run repeatedly. --show prints each user's current "
        "carried-over days."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show changes without saving.")
        parser.add_argument("--user", help="Only this user (email).")
        parser.add_argument("--show", action="store_true", help="Print each user's current carry-over.")

    def handle(self, *args, **opts):
        users = User.objects.filter(is_active=True)
        if opts.get("user"):
            users = users.filter(email__iexact=opts["user"])
        pinned = failed = 0
        for user in users.iterator():
            # One bad record mustn't stop everyone else's.
            try:
                year_start = record_opening_year(user, dry_run=opts["dry_run"])
                if year_start:
                    pinned += 1
                    if opts["verbosity"] > 1 or opts["dry_run"]:
                        self.stdout.write(
                            f"{user.email}: carry-over {user.carry_over_leave} pinned to the year from {year_start}"
                        )
                if opts["show"]:
                    bal = leave_balance(user)
                    self.stdout.write(f"{user.email}: {bal.carried_over} carried into {bal.year_start}")
            except Exception:  # noqa: BLE001 - log and carry on
                failed += 1
                logger.exception("leave_rollover failed for user %s", user.pk)
        prefix = "Would pin" if opts["dry_run"] else "Pinned"
        msg = f"{prefix} {pinned} user(s)."
        if failed:
            msg += f" {failed} failed (see log)."
            self.stdout.write(self.style.WARNING(msg))
        else:
            self.stdout.write(self.style.SUCCESS(msg))
