"""Org-unit categories (docs/planning/unit_silos.md, Phase 3)."""

from django.db.models import Count, Q
from django.urls import reverse_lazy
from django.views.generic import CreateView, DeleteView, DetailView, UpdateView

from chaotica_utils.mixins import SecurePermissionRequiredMixin as PermissionRequiredMixin
from chaotica_utils.views import ChaoticaBaseView

from ..forms import UnitCategoryForm
from ..models import InheritMode, UnitCategory

__all__ = [
    "UnitCategoryDetailView",
    "UnitCategoryCreateView",
    "UnitCategoryUpdateView",
    "UnitCategoryDeleteView",
]


class UnitCategoryBaseView(PermissionRequiredMixin, ChaoticaBaseView):
    model = UnitCategory
    # Units (and so their grouping) are visible to everyone (D8).
    permission_required = "jobtracker.view_organisationalunit"
    accept_global_perms = True
    return_403 = True

    def get_success_url(self):
        return reverse_lazy("unitcategory_detail", kwargs={"slug": self.object.slug})


class UnitCategoryDetailView(UnitCategoryBaseView, DetailView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        active = Q(members__left_date__isnull=True, members__member__is_active=True)
        context["units"] = list(
            self.object.units.annotate(
                active_member_count=Count("members__member", filter=active, distinct=True)
            ).select_related("category")
        )
        context["silo_overrides"] = sum(
            1 for u in context["units"] if u.silo_mode != InheritMode.INHERIT
        )
        return context


class UnitCategoryCreateView(UnitCategoryBaseView, CreateView):
    form_class = UnitCategoryForm
    permission_required = "jobtracker.add_unitcategory"
    permission_object = UnitCategory


class UnitCategoryUpdateView(UnitCategoryBaseView, UpdateView):
    form_class = UnitCategoryForm
    permission_required = "jobtracker.change_unitcategory"


class UnitCategoryDeleteView(UnitCategoryBaseView, DeleteView):
    """Delete a category; its units become uncategorised (SET_NULL)."""

    permission_required = "jobtracker.delete_unitcategory"
    success_url = reverse_lazy("organisationalunit_list")

    def get_success_url(self):
        return self.success_url
