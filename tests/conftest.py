from contextlib import contextmanager

import pytest
from dynamic_preferences.registries import global_preferences_registry

from ephios.core.plugins import get_all_plugins


@pytest.fixture(autouse=True)
def _stock_test_settings(settings):
    # Stock ephios sets COMPRESS_ENABLED = not DEBUG; Django's TestCase forces DEBUG = False,
    # which would try to compress unbuilt statici18n bundles during tests.
    settings.COMPRESS_ENABLED = False
    settings.COMPRESS_PRECOMPILERS = ()
    settings.SECURE_SSL_REDIRECT = False
    settings.ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]


@contextmanager
def only(*modules):
    preferences = global_preferences_registry.manager()
    before = preferences["general__enabled_plugins"]
    preferences["general__enabled_plugins"] = list(modules)
    try:
        yield
    finally:
        preferences["general__enabled_plugins"] = before


def enable_plugins(test):
    preferences = global_preferences_registry.manager()
    # The preference is cached outside the test transaction, so it is put back by hand.
    test.addCleanup(
        preferences.__setitem__,
        "general__enabled_plugins",
        preferences["general__enabled_plugins"],
    )
    preferences["general__enabled_plugins"] = [
        plugin.module for plugin in get_all_plugins() if getattr(plugin, "visible", True)
    ]
