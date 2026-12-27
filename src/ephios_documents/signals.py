from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.template.loader import render_to_string
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from ephios.core import signals as core_signals
from ephios.core.models import Event, Shift
from ephios.core.signals import (
    HTML_EVENT_INFO,
    HTML_SHIFT_INFO,
    event_forms,
    insert_html,
    nav_link,
    register_group_permission_fields,
    shift_copy,
    shift_forms,
)
from ephios.extra.permissions import PermissionField
from ephios.modellogging.recorders import register_log_recorders
from ephios_documents.forms import AttachedDocumentForm
from ephios_documents.models import (
    Document,
    DocumentLink,
    DocumentLinkLogRecorder,
    target_lookup,
)
from ephios_documents.views import DocumentListView


@receiver(nav_link, dispatch_uid="ephios_documents.signals.nav_link")
def add_nav_link(sender, request, **kwargs):
    if not any(map(request.user.has_perm, DocumentListView.permission_required)):
        return []
    return [
        {
            "label": _("Documents"),
            "url": reverse_lazy("documents:document_list"),
            "active": request.resolver_match and request.resolver_match.app_name == "documents",
            "group": _("Management"),
        }
    ]


@receiver(event_forms, dispatch_uid="ephios_documents.signals.documents_event_forms")
@receiver(shift_forms, dispatch_uid="ephios_documents.signals.documents_shift_forms")
def documents_forms(sender, request, event=None, shift=None, **kwargs):
    return [AttachedDocumentForm.bound(request, event or shift)]


@receiver(
    insert_html, sender=HTML_EVENT_INFO, dispatch_uid="ephios_documents.signals.event_info"
)
@receiver(
    insert_html, sender=HTML_SHIFT_INFO, dispatch_uid="ephios_documents.signals.shift_info"
)
def display_files(request, event=None, shift=None, **kwargs):
    documents = Document.objects.viewable_by(request.user).attached_to(event or shift)
    if documents:
        return render_to_string(
            "documents/document_attachment.html", {"documents": documents}, request
        )
    return ""


@receiver(
    register_group_permission_fields,
    dispatch_uid="ephios_documents.signals.register_group_permission_fields",
)
def group_permission_fields(sender, **kwargs):
    return [
        (
            "document_change",
            PermissionField(
                label=_("Can change files"),
                help_text=_("If checked, users in this group can add, edit and delete files."),
                permissions=[
                    "documents.add_document",
                    "documents.change_document",
                    "documents.delete_document",
                ],
            ),
        ),
    ]


def copy_event_documents(sender, event, copy, request, **kwargs):
    for document in Document.objects.viewable_by(request.user).attached_to(event):
        document.attach_to(request.user, copy)


event_copy = getattr(core_signals, "event_copy", None)
if event_copy is not None:
    event_copy.connect(
        copy_event_documents,
        dispatch_uid="ephios_documents.signals.event_copy",
    )


@receiver(shift_copy, dispatch_uid="ephios_documents.signals.shift_copy")
@transaction.atomic
def copy_shift_links(sender, shift, copies, **kwargs):
    # Copies share the stored file, each through its own link, so unlinking one keeps the rest.
    document_ids = list(
        DocumentLink.objects.attached_to(shift).values_list("document_id", flat=True)
    )
    for created in copies:
        for document_id in document_ids:
            DocumentLink.objects.get_or_create(document_id=document_id, **target_lookup(created))


@receiver(post_delete, sender=Event, dispatch_uid="ephios_documents.signals.unlink_deleted_event")
@receiver(post_delete, sender=Shift, dispatch_uid="ephios_documents.signals.unlink_deleted_shift")
def unlink_deleted(sender, instance, **kwargs):
    # Other records that carry files drop their links through their GenericRelation.
    DocumentLink.objects.attached_to(instance).delete()


@receiver(register_log_recorders, dispatch_uid="ephios_documents.signals.log_recorders")
def log_recorders(sender, **kwargs):
    return [DocumentLinkLogRecorder]
