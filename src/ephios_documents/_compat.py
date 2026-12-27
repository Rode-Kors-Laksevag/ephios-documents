import shutil
from pathlib import Path

from django.conf import settings
from django.db import models


def foreign_key(to, on_delete, related_name=None, verbose_name=None, **options):
    """A nullable foreign key; its index is declared and named in Meta.indexes."""
    options = {"null": True, "blank": True, "db_index": False} | options
    return models.ForeignKey(
        to, on_delete, related_name=related_name, verbose_name=verbose_name, **options
    )


def indexes(prefix, *fields):
    """A named index on each of these foreign keys."""
    return [models.Index(fields=[field], name=f"{prefix}_{field}_idx") for field in fields]


def get_usercontent_quota():
    """Return ``(used, free)`` bytes for user content, falling back cleanly if unset."""
    quota_fn = getattr(settings, "GET_USERCONTENT_QUOTA", None)
    if callable(quota_fn):
        return quota_fn()
    media_root = Path(getattr(settings, "MEDIA_ROOT", "."))
    if not media_root.exists():
        return 0, 0
    used = sum(path.stat().st_size for path in media_root.rglob("*") if path.is_file())
    return used, shutil.disk_usage(media_root).free
