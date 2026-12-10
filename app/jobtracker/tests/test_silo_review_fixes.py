"""Fixes from the full review of the unit silos branch (docs/planning/unit_silos.md)."""

from datetime import timedelta

from jobtracker.models import TimeSlotComment

from .test_access_matrix import AccessMatrixBase


class ClearRangeCommentTests(AccessMatrixBase):
    def test_splitting_a_comment_keeps_its_author_and_unit(self):
        TimeSlotComment.objects.create(
            user=self.a_consultant, start=self.start, end=self.end + timedelta(days=4),
            comment="Away at a conference", created_by=self.a_scheduler, unit=self.alpha,
        )
        middle = (self.start + timedelta(days=2)).date()
        affected, created = self.a_consultant.clear_timeslot_comments_in_range(middle, middle)
        self.assertEqual(len(affected), 1)
        self.assertEqual(len(created), 2)
        for piece in created:
            self.assertEqual(piece.created_by, self.a_scheduler)
            self.assertEqual(piece.unit, self.alpha)
            self.assertEqual(piece.comment, "Away at a conference")
        self.assertEqual(TimeSlotComment.objects.filter(user=self.a_consultant).count(), 2)
