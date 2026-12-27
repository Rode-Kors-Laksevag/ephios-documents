from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms import (
    FileInput,
    Form,
    ModelForm,
    ModelMultipleChoiceField,
)
from django.template.defaultfilters import filesizeformat
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django_select2.forms import Select2MultipleWidget

from ephios.core.forms.events import BasePluginFormMixin
from ephios_documents.models import MAX_FILE_SIZE, Document, DocumentLink


def validate_uploads(uploads):
    uploads = [upload for upload in uploads if upload]
    if not uploads:
        return
    if any(upload.size > MAX_FILE_SIZE for upload in uploads):
        raise ValidationError(
            _("Files can be up to %(limit)s."),
            params={"limit": filesizeformat(MAX_FILE_SIZE)},
        )
    _used, free = settings.GET_USERCONTENT_QUOTA()
    if sum(upload.size for upload in uploads) > free:
        raise ValidationError(
            _("The file is too large. There are only %(quota)s available."),
            params={"quota": filesizeformat(free)},
        )


class DocumentForm(ModelForm):
    class Meta:
        model = Document
        fields = ["title", "file"]
        labels = {"title": _("Title"), "file": _("File")}
        widgets = {"file": FileInput()}

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop("request")
        super().__init__(*args, **kwargs)

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if "file" in self.changed_data:
            validate_uploads([upload])
        return upload

    def save(self, commit=True):
        if not commit:
            raise ValueError("Document uploads must be saved atomically.")
        with transaction.atomic():
            if self.instance._state.adding:
                self.instance = Document.objects.upload(
                    self.request.user, self.cleaned_data["file"], title=self.cleaned_data["title"]
                )
                return self.instance
            stored = Document.objects.select_for_update().get(pk=self.instance.pk)
            if not self.request.user.has_perm("documents.change_document"):
                raise PermissionDenied
            if any(
                not Document.objects.may_change_target(self.request.user, link.target)
                for link in stored.links.all()
            ):
                raise PermissionDenied(
                    "You must be allowed to edit every linked record to replace a shared file."
                )
            if "file" in self.changed_data:
                replacement = Document.objects.store_orphan(
                    self.request.user, self.cleaned_data["file"], title=self.cleaned_data["title"]
                )
                # The new version takes over every link; the update form keeps the old file.
                for target in [link.target for link in stored.links.all()]:
                    Document.objects.unlink(target, stored)
                    Document.objects.link(target, replacement)
                self.instance = replacement
            else:
                self.instance.save(update_fields=["title", "updated_at"])
        return self.instance


class AttachedDocumentForm(BasePluginFormMixin, Form):
    documents = ModelMultipleChoiceField(
        queryset=Document.objects.none(),
        required=False,
        widget=Select2MultipleWidget,
        label=_("Attached files"),
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("prefix", "documents")
        self.target = kwargs.pop("target")
        self.request = kwargs.pop("request")
        super().__init__(*args, **kwargs)
        available = Document.objects.viewable_by(self.request.user).filter(embedded=False)
        carried = available.filter(links__in=self.carried_links())
        field = self.fields["documents"]
        field.queryset = available
        field.initial = list(carried)
        if self.request.user.has_perm("documents.add_document"):
            field.help_text = format_html(
                _(
                    'Select uploaded files to attach, or <a href="{url}">upload a new file</a>.'
                ),
                url=reverse("documents:document_create"),
            )
        else:
            field.help_text = _("Select uploaded files to attach.")

    def links(self):
        if not (self.target and self.target.pk):
            return DocumentLink.objects.none()
        return DocumentLink.objects.attached_to(self.target)

    def carried_links(self):
        # The pictures a page shows in its text are not files it carries.
        return self.links().exclude(document__embedded=True)

    def save(self):
        if not (self.target and self.target.pk):
            return
        selected = list(self.cleaned_data["documents"])
        selected_ids = {document.pk for document in selected}
        with transaction.atomic():
            carried_links = self.carried_links().filter(
                document__in=self.fields["documents"].queryset
            )
            existing_ids = set(carried_links.values_list("document_id", flat=True))
            for link in carried_links.exclude(document_id__in=selected_ids):
                link.remove(self.request.user)
            for document in selected:
                if document.pk not in existing_ids:
                    document.attach_to(self.request.user, self.target)

    @property
    def heading(self):
        return _("Attach files")

    def is_function_active(self):
        return self.carried_links().exists()
