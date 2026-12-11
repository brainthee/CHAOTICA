"""How audit-event diffs read on Activity tabs."""

from django.test import SimpleTestCase


class AuditDisplayTests(SimpleTestCase):
    def test_labels_read_the_same_old_and_new(self):
        from chaotica_utils.templatetags.audit_tags import audit_label

        self.assertEqual(audit_label("start_date"), "Start date")
        self.assertEqual(audit_label("Start date"), "Start date")
        self.assertEqual(audit_label("skillsRequired"), "Skills required")

    def test_empty_values_show_as_nothing(self):
        from chaotica_utils.templatetags.audit_tags import audit_value

        self.assertEqual(audit_value(""), "∅")
        self.assertEqual(audit_value(None), "∅")
        self.assertEqual(audit_value(False), False)
        self.assertEqual(audit_value(0), 0)

    def test_json_changes_name_the_keys(self):
        from chaotica_utils.audit import _readable_json

        self.assertEqual(
            _readable_json({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 4}),
            ["2 items", "3 items (changed: b, c)"],
        )
        self.assertEqual(_readable_json(None, [1, 2]), [None, "2 items"])
