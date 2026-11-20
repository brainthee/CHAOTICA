"""Billing codes — read + create/update, mirroring the billing-code UI."""

from django.db.models import Prefetch
from rest_framework import permissions
from rest_framework.response import Response

from ....models import BillingCode, BillingCodeAssignment
from .. import filters
from ..base import ApiV1Mixin, BaseReadOnlyAPIViewSet
from ..serializers import (
    BillingCodeSerializer,
    BillingCodeDetailSerializer,
    BillingCodeWriteSerializer,
)


class BillingCodeModelPermission(permissions.BasePermission):
    """Map HTTP method → the same Django model permission the UI requires:
    view to read, add to create, change to update. (Delete is not exposed.)"""

    message = "You do not have permission to perform this action on billing codes."

    _PERMS = {
        "GET": "jobtracker.view_billingcode",
        "HEAD": "jobtracker.view_billingcode",
        "OPTIONS": "jobtracker.view_billingcode",
        "POST": "jobtracker.add_billingcode",
        "PUT": "jobtracker.change_billingcode",
        "PATCH": "jobtracker.change_billingcode",
    }

    def has_permission(self, request, view):
        perm = self._PERMS.get(request.method)
        if perm is None:
            # Unsupported verb (e.g. DELETE): don't mask it as 403 — let the
            # viewset's http_method_names answer 405 Method Not Allowed.
            return True
        return bool(request.user.has_perm(perm))


class BillingCodeViewSet(BaseReadOnlyAPIViewSet):
    """Billing codes the caller can reach.

    Read is scoped exactly like the UI list (``BillingCode.objects.for_user`` via
    the ``billing_code.view`` policy scope); writes reproduce the UI's model
    permissions (``add_billingcode`` / ``change_billingcode``). Billing codes
    carry no money, so all fields are exposed. Assignments are read-only here.
    """

    policy_scope = "billing_code.view"
    http_method_names = ["get", "head", "options", "post", "put", "patch"]
    permission_classes = ApiV1Mixin.permission_classes + [BillingCodeModelPermission]
    filterset_class = filters.BillingCodeFilter
    ordering_fields = ("code", "is_closed", "is_chargeable")
    ordering = ("code",)
    search_fields = ("code", "client__name")

    def get_base_queryset(self):
        return BillingCode.objects.select_related("client").prefetch_related(
            Prefetch(
                "assignments",
                queryset=BillingCodeAssignment.objects.select_related(
                    "job", "job__client", "phase", "phase__job", "project", "created_by"
                ).order_by("-start_date", "-created_at"),
            )
        )

    def get_serializer_class(self):
        if self.action in ("create", "update", "partial_update"):
            return BillingCodeWriteSerializer
        if self.action == "retrieve":
            return BillingCodeDetailSerializer
        return BillingCodeSerializer

    def _detail_response(self, instance, status):
        """Re-serialize a written code in the read ('detail') shape so create /
        update responses match GET rather than echoing the write payload."""
        instance = (
            self.get_base_queryset()
            .filter(pk=instance.pk)
            .first()
        )
        out = BillingCodeDetailSerializer(instance, context=self.get_serializer_context())
        return Response(out.data, status=status)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        return self._detail_response(serializer.instance, status=201)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        return self._detail_response(serializer.instance, status=200)
