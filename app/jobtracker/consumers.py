"""WebSocket consumer for live scheduler delta updates.

A client opens a socket for the scope it is viewing (global / job / phase). On
connect we authorise against the same ``view_job_schedule`` permission the
members/slots read views enforce, then join the scope's broadcast group. When a
mutation commits a ScheduleAction, :mod:`jobtracker.broadcast` fans the delta out
to the relevant group(s) and each connected client applies it to its vis DataSet.
"""
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.db import database_sync_to_async

from .utils import (
    SlotDetailVisibility,
    can_view_job_schedule as _can_view_job,
)
from .schedule_history import filter_delta_for_viewer
from chaotica_utils.realtime import user_group


VISIBILITY_TTL_SECONDS = 60


class ScheduleConsumer(AsyncJsonWebsocketConsumer):
    group_name = None
    # What this connection may see (SlotDetailVisibility, built at connect).
    # Every broadcast is filtered per connection: the global board keeps only
    # the people it shows; a job / phase board draws the team's other work as
    # Busy.
    visibility = None
    people_only = False

    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await _close_signed_out(self)
            return

        group = await self._resolve_group(user)
        if group is None:
            await self.close()
            return

        self.group_name = group
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        # Also on the user's own group, so revoking their access closes it.
        self.user_group = user_group(user.pk)
        await self.channel_layer.group_add(self.user_group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        if self.group_name:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
        if getattr(self, "user_group", None):
            await self.channel_layer.group_discard(self.user_group, self.channel_name)

    async def force_disconnect(self, event):
        await _force_disconnect(self, event)

    async def unread_changed(self, event):
        # Sent to the user group for ws/me/; nothing to do here, but a missing
        # handler would raise and drop the socket.
        pass

    @database_sync_to_async
    def _resolve_group(self, user):
        """Authorise the requested scope and return its broadcast group name, or
        None if the user may not view it."""
        return self._authorise(user)

    def _authorise(self, user):
        """:meth:`_resolve_group`'s check, also re-run on every visibility
        rebuild (so losing access to the job closes the board)."""
        import time

        from .models import Job, Phase

        self._vis_built = time.monotonic()

        kwargs = self.scope["url_route"]["kwargs"]
        job_id = kwargs.get("job_id")
        phase_id = kwargs.get("phase_id")

        if phase_id:
            phase = Phase.objects.select_related("job__unit").filter(pk=phase_id).first()
            if not phase or not _can_view_job(user, phase.job, phase):
                return None
            from .job_visibility import can_view_phase

            if not can_view_phase(user, phase):
                return None  # a guest on another of the job's phases (D13)
            self._vis_jobs = [phase.job_id]
            self.visibility = SlotDetailVisibility(user, jobs=self._vis_jobs)
            return "schedule_phase_{}".format(phase_id)

        if job_id:
            job = Job.objects.select_related("unit").filter(pk=job_id).first()
            if not job or not _can_view_job(user, job):
                return None
            self._vis_jobs = [job.pk]
            self.visibility = SlotDetailVisibility(user, jobs=self._vis_jobs)
            return "schedule_job_{}".format(job_id)

        # Global scope — any authenticated user may join, but the shared global
        # broadcast must be filtered to the slots this user could see in the
        # calendar (mirrors the global slots view's view_users_schedule filter).
        self._vis_jobs = None
        self.visibility = SlotDetailVisibility(user)
        self.people_only = True
        return "schedule_global"

    # Group message handler: broadcast.py sends {"type": "schedule.delta", ...}.
    async def schedule_delta(self, event):
        # Visibility is cached per connection; rebuild it now and then so a
        # job moving unit, a client being restricted or a silo being switched
        # on reaches open boards without a reconnect.
        import time

        now = time.monotonic()
        if now - getattr(self, "_vis_built", now) > VISIBILITY_TTL_SECONDS:
            self._vis_built = now
            if not await self._rebuild():
                await self.close()
                return
        delta = await database_sync_to_async(filter_delta_for_viewer)(
            event["delta"], self.visibility, self.people_only
        )
        await self.send_json({"type": "delta", "delta": delta})

    async def _rebuild(self):
        return await database_sync_to_async(self.refresh)()

    def refresh(self):
        """Re-read the user (their permissions are cached on the instance, so
        a revoked grant would otherwise never land) and re-authorise the
        scope; False when they may no longer view it."""
        from chaotica_utils.models import User

        user = User.objects.filter(pk=self.scope["user"].pk, is_active=True).first()
        if user is None:
            return False
        self.scope["user"] = user
        return self._authorise(user) is not None


class MeConsumer(AsyncJsonWebsocketConsumer):
    """``ws/me/``: the signed-in user's own live channel. Sends
    ``{"type": "unread", "count": N}`` on connect and whenever their
    notifications change."""

    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await _close_signed_out(self)
            return
        self.group_name = user_group(user.pk)
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self._send_unread()

    async def disconnect(self, code):
        if getattr(self, "group_name", None):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    @database_sync_to_async
    def _unread(self):
        from notifications.selectors import unread_count

        return unread_count(self.scope["user"])

    async def _send_unread(self):
        await self.send_json({"type": "unread", "count": await self._unread()})

    async def unread_changed(self, event):
        await self._send_unread()

    async def force_disconnect(self, event):
        await _force_disconnect(self, event)


async def _close_signed_out(consumer):
    """Refuse a signed-out socket with 4401, not a bare handshake rejection.

    A rejected handshake reaches the browser only as code 1006, the same as a
    dropped connection, so it would keep retrying. Accepting and closing with
    4401 tells it the session has ended (``templates/js/session.js``)."""
    await consumer.accept()
    await consumer.close(code=4401)


async def _force_disconnect(consumer, event):
    if event.get("ticket_only") and not consumer.scope.get("ws_ticket"):
        return
    await consumer.close(code=4401)
