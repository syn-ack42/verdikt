"""Every built-in plugin must ship its help text, also in the installed package."""

import pytest

from verdikt.plugins.ao3 import AO3Plugin
from verdikt.plugins.immich import ImmichPlugin
from verdikt.plugins.royalroad import RoyalRoadPlugin
from verdikt.plugins.storage import StoragePlugin


@pytest.mark.parametrize("plugin", [AO3Plugin, ImmichPlugin, RoyalRoadPlugin, StoragePlugin])
def test_help_markdown_present(plugin):
    assert plugin.help_markdown().strip()
