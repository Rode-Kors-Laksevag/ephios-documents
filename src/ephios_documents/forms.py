from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms import (
    FileField,
    FileInput,
    Form,
    ModelForm,
    ModelMultipleChoiceField,
)
from django.template.defaultfilters import filesizeformat
from django.utils.translation import gettext_lazy as _
from django_select2.forms import Select2MultipleWidget

from ephios.core.forms.events import BasePluginFormMixin
from ephios_documents._compat import get_usercontent_quota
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
    _used, free = get_usercontent_quota()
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
    template_name = "documents/attached_document_form.html"

    documents = ModelMultipleChoiceField(
        queryset=Document.objects.none(),
        required=False,
        widget=Select2MultipleWidget,
        label=_("Attached files"),
    )
    upload = FileField(required=False, label=_("Upload a file"))

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("prefix", "documents")
        self.target = kwargs.pop("target")
        self.request = kwargs.pop("request")
        super().__init__(*args, **kwargs)
        carried = Document.objects.filter(links__in=self.carried_links())
        field = self.fields["documents"]
        field.queryset = carried
        field.initial = list(carried)
        # Files are taken off one by one; the field has no cross that clears them all.
        field.widget.attrs["data-allow-clear"] = "false"

    @classmethod
    def bound(cls, request, target):
        """The form for this record, bound to what the request posted."""
        return cls(request.POST or None, request.FILES or None, request=request, target=target)

    def clean_upload(self):
        upload = self.cleaned_data.get("upload")
        validate_uploads([upload])
        return upload

    def links(self):
        if not (self.target and self.target.pk):
            return DocumentLink.objects.none()
        return DocumentLink.objects.attached_to(self.target)

    def carried_links(self):
        # The pictures a page shows in its text are not files it carries.
        return self.links().exclude(document__embedded=True)

    def save(self):
        with transaction.atomic():
            for link in self.carried_links().exclude(document__in=self.cleaned_data["documents"]):
                link.remove(self.request.user)
                link.document.delete_if_unused()
            if upload := self.cleaned_data.get("upload"):
                Document.objects.upload(self.request.user, upload, target=self.target)

    @property
    def heading(self):
        return _("Attach files")

    def is_function_active(self):
        return self.links().exists()
