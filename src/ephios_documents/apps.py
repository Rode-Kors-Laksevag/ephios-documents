from django.utils.translation import gettext_lazy as _

from ephios.core.plugins import PluginConfig


class PluginApp(PluginConfig):
    name = "ephios_documents"
    label = "documents"

    class EphiosPluginMeta:
        name = _("Documents")
        author = "Laksevåg Røde Kors"
        description = _(
            "Attach and manage files for events, shifts, and other extensible models."
        )

    def ready(self):
        from . import signals  # noqa: F401
