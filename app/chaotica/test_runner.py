"""Test runner: Django's, with parallel workers kept apart in Redis.

``manage.py test --parallel N`` gives every worker its own copy of the test
database, but the workers are forked from one process and so share its cache
key prefix (``settings.py`` sets one per run). Tests flip constance settings
(``override_config``) and fill throttle counters through that cache, and
broadcast live updates over the Redis channel layer, so without prefixes of
their own the workers would see each other's values and messages.
"""

import os

from django.test.runner import DiscoverRunner, ParallelTestSuite, _init_worker


def _init_isolated_worker(*args, **kwargs):
    _init_worker(*args, **kwargs)
    from django.conf import settings
    from django.core.cache import caches

    prefix = "test-{}".format(os.getpid())
    settings.CACHES["default"]["KEY_PREFIX"] = prefix
    # The cache object may already exist (constance holds it); change it in place.
    caches["default"].key_prefix = prefix
    # Live-update broadcasts too: a fresh channel layer under this prefix.
    from channels.layers import channel_layers

    settings.CHANNEL_LAYERS["default"].setdefault("CONFIG", {})["prefix"] = "asgi-" + prefix
    channel_layers.backends = {}


class IsolatedParallelTestSuite(ParallelTestSuite):
    init_worker = _init_isolated_worker


class ChaoticaTestRunner(DiscoverRunner):
    parallel_test_suite = IsolatedParallelTestSuite

    def setup_databases(self, **kwargs):
        if self.keepdb and self.parallel > 1:
            _drop_stale_clones(self.parallel)
        return super().setup_databases(**kwargs)


def _drop_stale_clones(count):
    """With ``--keepdb`` Django migrates the main test database but reuses
    the workers' copies as they are, so after a new migration they'd run old
    schema. Drop any copy missing a migration that's on disk; Django then
    clones it afresh from the (migrated) main test database."""
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader

    if connection.vendor != "mysql":
        return
    test_name = connection.settings_dict.get("TEST", {}).get("NAME") or (
        "test_" + connection.settings_dict["NAME"]
    )
    on_disk = set(MigrationLoader(None, ignore_no_migrations=True).graph.nodes)
    with connection.cursor() as cursor:
        for n in range(1, count + 1):
            clone = "{}_{}".format(test_name, n)
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name = %s",
                [clone],
            )
            if not cursor.fetchone()[0]:
                continue
            try:
                cursor.execute("SELECT app, name FROM `{}`.django_migrations".format(clone))
                applied = set(cursor.fetchall())
            except Exception:
                applied = set()
            if on_disk - applied:
                print("Dropping out-of-date test database clone {}...".format(clone))
                cursor.execute("DROP DATABASE `{}`".format(clone))
