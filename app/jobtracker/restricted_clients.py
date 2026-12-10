"""Hide restricted clients' pages from people not involved with them (D7):
every ``client/<slug>/...`` route answers 404, as if the client didn't exist.
Lists, pickers, search and the API use :func:`jobtracker.silo.visible_clients`."""

from django.http import Http404

from .silo import can_see_client, restricted_clients_apply


class RestrictedClientMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        name = (match.url_name or "") if match else ""
        slug = view_kwargs.get("client_slug")
        if slug is None and name.startswith("client_"):
            slug = view_kwargs.get("slug")
        if not slug or not request.user.is_authenticated:
            return None
        if not restricted_clients_apply(request.user):
            return None
        from .models import Client

        client = Client.objects.filter(slug=slug).only("pk", "is_restricted").first()
        if client is not None and not can_see_client(request.user, client):
            raise Http404("No such client")
        return None
