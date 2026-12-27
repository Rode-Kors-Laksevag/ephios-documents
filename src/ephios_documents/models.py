from functools import reduce
from operator import or_
from pathlib import PurePosixPath
from uuid import uuid4

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRel
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.dispatch import receiver
from django.template.defaultfilters import filesizeformat
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from guardian.shortcuts import get_objects_for_user

from ephios.core.models import Event, Shift
from ephios.modellogging.log import (
    ModelFieldsLogConfig,
    dont_log,
    register_model_for_logging,
    update_log,
)
from ephios.modellogging.recorders import InstanceActionType, M2MLogRecorder

MAX_FILE_SIZE = 30 * 1024 * 1024


def upload_path(instance, filename):
    return f"documents/{uuid4().hex}/{PurePosixPath(filename.replace(chr(92), '/')).name}"


def signed_in(user):
    """Whether this is a signed-in, active account."""
    return bool(user and user.is_authenticated and user.is_active)


def target_lookup(target):
    """The DocumentLink field values that point a link at ``target``."""
    return {
        "content_type": ContentType.objects.get_for_model(target, for_concrete_model=False),
        "object_id": target.pk,
    }


def carrying_models():
    """Besides events and shifts, files go on the models with a GenericRelation to DocumentLink."""
    return tuple({
        relation.field.model
        for relation in DocumentLink._meta.get_fields(include_hidden=True)
        if isinstance(relation, GenericRel)
    })


class DocumentQuerySet(models.QuerySet):
    def viewable_by(self, user):
        if not signed_in(user):
            return self.none()
        # A file with a target always follows its target's visibility. Only unlinked
        # uploads may be browsed by their uploader or by whoever may delete files.
        orphan = Q(links__isnull=True, uploader=user)
        if user.has_perm("documents.delete_document"):
            orphan = Q(links__isnull=True)
        return self.filter(Q(links__in=DocumentLink.objects.viewable_by(user)) | orphan).distinct()

    def attached_to(self, target):
        return self.filter(links__in=DocumentLink.objects.attached_to(target))


class DocumentManager(models.Manager.from_queryset(DocumentQuerySet)):
    def store_orphan(self, user, upload, *, title=None, embedded=False):
        # Only the uploader sees the file until it is linked; the caller decides what may be uploaded.
        if not signed_in(user):
            raise PermissionDenied
        filename = PurePosixPath(upload.name.replace(chr(92), "/")).name
        return self.create(
            title=title or filename,
            filename=filename,
            file=upload,
            uploader=user,
            embedded=embedded,
            content_type=getattr(upload, "content_type", None) or "application/octet-stream",
        )

    def upload(self, user, upload, *, title=None, target=None):
        if not signed_in(user):
            raise PermissionDenied
        if target is None and not user.has_perm("documents.add_document"):
            raise PermissionDenied
        if target is not None and not self.may_change_target(user, target):
            raise PermissionDenied
        if upload.size > MAX_FILE_SIZE:
            raise ValidationError(
                _("Files can be up to %(limit)s."), params={"limit": filesizeformat(MAX_FILE_SIZE)}
            )
        with transaction.atomic():
            document = self.store_orphan(user, upload, title=title)
            if target is not None:
                self.link(target, document)
            return document

    def may_change_target(self, user, target):
        if not signed_in(user):
            return False
        if isinstance(target, Shift):
            return user.has_perm("core.change_event", target.event)
        if isinstance(target, Event):
            return user.has_perm("core.change_event", target)
        if isinstance(target, carrying_models()):
            return target.may_change(user)
        return False

    def link(self, target, document):
        __, created = DocumentLink.objects.get_or_create(document=document, **target_lookup(target))
        if created:
            record_link_change(target, "added_pks", document)

    def unlink(self, target, document):
        DocumentLink.objects.attached_to(target).filter(document=document).delete()
        record_link_change(target, "removed_pks", document)


class Document(models.Model):
    title = models.CharField(max_length=255)
    filename = models.CharField(max_length=255)
    file = models.FileField(upload_to=upload_path, max_length=1024)
    content_type = models.CharField(max_length=255, default="application/octet-stream")
    # A picture a page shows in itself, rather than a file a record carries.
    embedded = models.BooleanField(default=False, verbose_name=_("Embedded"))
    uploader = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="uploaded_documents",
        null=True,
        blank=True,
        db_index=False,
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = DocumentManager()

    class Meta:
        ordering = ["title", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["file"], name="unique_document_storage_path"),
        ]
        indexes = [
            models.Index(fields=["uploader"], name="document_uploader_idx"),
        ]

    def __str__(self):
        return str(self.title)

    def get_absolute_url(self):
        return reverse("documents:document_detail", args=[self.pk])

    @transaction.atomic
    def attach_to(self, user, target):
        if (
            not Document.objects.may_change_target(user, target)
            or not Document.objects.viewable_by(user).filter(pk=self.pk).exists()
        ):
            raise PermissionDenied
        Document.objects.select_for_update().get(pk=self.pk)
        Document.objects.link(target, self)
        return DocumentLink.objects.attached_to(target).get(document=self)

    def show_on(self, page):
        DocumentLink.objects.get_or_create(document=self, **target_lookup(page))

    @transaction.atomic
    def delete_if_unused(self):
        # No permission check: the caller decides that an unlinked file may go.
        if self.links.exists():
            return
        self.delete()

    @transaction.atomic
    def delete_orphan(self, user):
        if not signed_in(user):
            raise PermissionDenied
        document = Document.objects.select_for_update().get(pk=self.pk)
        if document.links.exists():
            raise ValidationError(gettext("Remove this document's links before deleting the file."))
        if document.uploader_id != user.pk and not user.has_perm("documents.delete_document"):
            raise PermissionDenied
        document.delete_if_unused()


@receiver(
    models.signals.post_delete,
    sender=Document,
    dispatch_uid="ephios_documents.models.delete_stale_file",
)
def delete_stale_file(sender, instance, using, **kwargs):
    if not instance.file or not instance.file.name:
        return
    storage = instance.file.storage
    name = instance.file.name

    def run_on_commit():
        if storage.exists(name):
            storage.delete(name)

    transaction.on_commit(run_on_commit, using=using)


class DocumentLinkQuerySet(models.QuerySet):
    def attached_to(self, target):
        return self.filter(**target_lookup(target))

    def viewable_by(self, user):
        if not signed_in(user):
            return self.none()
        events = get_objects_for_user(user, "core.view_event", Event.all_objects.all())
        # Every other model that carries files says who may see a record of it.
        visible = [
            (Event, events),
            (Shift, Shift.objects.filter(event__in=events)),
            *((model, model._default_manager.viewable_by(user)) for model in carrying_models()),
        ]
        return self.filter(
            reduce(
                or_,
                (
                    Q(
                        content_type=ContentType.objects.get_for_model(
                            model, for_concrete_model=False
                        ),
                        object_id__in=records.values("pk"),
                    )
                    for model, records in visible
                ),
            )
        )


@dont_log
class DocumentLink(models.Model):
    document = models.ForeignKey(
        Document, on_delete=models.PROTECT, related_name="links", db_index=False
    )
    content_type = models.ForeignKey(
        ContentType, on_delete=models.CASCADE, related_name="+", db_index=False
    )
    object_id = models.PositiveBigIntegerField()
    target = GenericForeignKey("content_type", "object_id", for_concrete_model=False)

    objects = DocumentLinkQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["document", "content_type", "object_id"], name="unique_document_target"
            ),
        ]
        indexes = [
            models.Index(fields=["document"], name="document_link_document_idx"),
            models.Index(fields=["content_type", "object_id"], name="document_link_target_idx"),
        ]

    @property
    def filename(self):
        return self.document.filename

    def __str__(self):
        return self.filename

    @transaction.atomic
    def remove(self, user):
        target = self.target
        if not Document.objects.may_change_target(user, target):
            raise PermissionDenied
        Document.objects.select_for_update().get(pk=self.document_id)
        Document.objects.unlink(target, self.document)
        # Unlinking never deletes the stored file; another link may still need it.


class DocumentLinkLogRecorder(M2MLogRecorder):
    """Records the files a record carries as M2MLogRecorder records a reversed many-to-many field.

    ``field`` is the record's GenericRelation to DocumentLink.
    """

    slug = "document-links"

    def __init__(self, field):
        super().__init__(field, reverse=True, verbose_name=_("Documents"))

    @property
    def key(self):
        return f"m2m-{self.field.related_query_name()}"

    def record(self, action: InstanceActionType, instance):
        if action != InstanceActionType.CHANGE:
            self.current = list(Document.objects.attached_to(instance))

    def serialize(self, action_type: InstanceActionType):
        data = {
            "field_name": "documents",
            "verbose_name": str(self.verbose_name),
            "added": Document._base_manager.filter(pk__in=self.added_pks),
            "removed": Document._base_manager.filter(pk__in=self.removed_pks),
        }
        if (current := getattr(self, "current", None)) is not None:
            data["current"] = current
        return data

    @classmethod
    def deserialize(cls, data, model, action_type: InstanceActionType):
        self = cls(None)
        self.label = data.get("verbose_name") or _("Documents")
        self.added = data["added"]
        self.removed = data["removed"]
        self.current = data.get("current", [])
        return self


def record_link_change(target, change, document):
    """Logs a file linked to or unlinked from ``target`` as m2m_changed does for M2MLogRecorder."""
    for recorder in getattr(target, "_log_recorders", []):
        if isinstance(recorder, DocumentLinkLogRecorder):
            getattr(recorder, change).add(document.pk)
            update_log(target, InstanceActionType.CHANGE)


register_model_for_logging(
    Document,
    ModelFieldsLogConfig(
        unlogged_fields=[
            "id",
            "file",
            "filename",
            "content_type",
            "uploader",
            "embedded",
            "created_at",
        ]
    ),
)
