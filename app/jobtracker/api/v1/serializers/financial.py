"""Billing codes and their dated assignments.

Billing codes carry no money of their own (that lives on users' loaded cost
rates and on job revenue), so every field here is safe to expose. Assignments
are read-only from this resource — they're created/edited from the job, phase or
project they attach to, gated on *those* objects' permissions.
"""

from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from ....models import BillingCode, Client
from ..fields import RefField, WebUrlField, make_ref, RefSerializer


class BillingCodeAssignmentSerializer(serializers.Serializer):
    """A dated link from a billing code to a job / phase / project (read-only)."""

    id = serializers.IntegerField()
    target = serializers.SerializerMethodField()
    start_date = serializers.DateField(allow_null=True)
    end_date = serializers.DateField(allow_null=True)
    is_current = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()
    created_by = RefField()

    @extend_schema_field(RefSerializer(allow_null=True))
    def get_target(self, assignment):
        return make_ref(assignment.target, self.context.get("request"))

    def get_is_current(self, assignment) -> bool:
        today = timezone.now().date()
        return (assignment.start_date is None or assignment.start_date <= today) and (
            assignment.end_date is None or assignment.end_date >= today
        )


class BillingCodeSerializer(serializers.ModelSerializer):
    """List representation of a billing code."""

    client = RefField()
    region = serializers.CharField()
    web_url = WebUrlField()

    class Meta:
        model = BillingCode
        fields = [
            "id",
            "code",
            "client",
            "is_chargeable",
            "is_recoverable",
            "is_internal",
            "is_closed",
            "region",
            "web_url",
        ]


class BillingCodeDetailSerializer(BillingCodeSerializer):
    """Retrieve representation: adds the code's assignments."""

    assignments = BillingCodeAssignmentSerializer(many=True, read_only=True)

    class Meta(BillingCodeSerializer.Meta):
        fields = BillingCodeSerializer.Meta.fields + ["assignments"]


class BillingCodeWriteSerializer(serializers.ModelSerializer):
    """Create / update payload — the same fields the billing-code UI edits.

    ``client`` is the client's integer id (null for an internal / WBS code).
    ``region`` is a 2-letter ISO country code (defaults to GB).
    """

    client = serializers.PrimaryKeyRelatedField(
        queryset=Client.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = BillingCode
        fields = [
            "id",
            "code",
            "client",
            "is_chargeable",
            "is_recoverable",
            "is_internal",
            "is_closed",
            "region",
        ]
        read_only_fields = ["id"]
