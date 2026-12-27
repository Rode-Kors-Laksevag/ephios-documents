from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.http import FileResponse, HttpResponseRedirect
from django.urls import reverse_lazy
from django.views.generic import DeleteView, DetailView, ListView, UpdateView

from ephios.extra.mixins import CustomPermissionRequiredMixin
from ephios_documents._compat import get_usercontent_quota
from ephios_documents.forms import DocumentForm
from ephios_documents.models import Document


class DocumentView(LoginRequiredMixin, DetailView):
    def get_queryset(self):
        return Document.objects.viewable_by(self.request.user)

    def get(self, request, *args, **kwargs):
        document = self.get_object()
        response = FileResponse(
            document.file.storage.open(document.file.name, "rb"),
            as_attachment=True,
            filename=document.filename,
            content_type="application/octet-stream",
        )
        response["Cache-Control"] = "private, no-store"
        return response


class DocumentListView(CustomPermissionRequiredMixin, ListView):
    # Whoever may open the upload, edit or delete page lands here after it.
    permission_required = (
        "documents.add_document",
        "documents.change_document",
        "documents.delete_document",
    )
    any_perm = True

    def get_queryset(self):
        return Document.objects.viewable_by(self.request.user).filter(embedded=False)

    def get_context_data(self, **kwargs):
        used, free = get_usercontent_quota()
        return super().get_context_data(quota_used=used, quota_free=free, **kwargs)


class DocumentUpdateView(CustomPermissionRequiredMixin, UpdateView):
    model = Document
    permission_required = "documents.change_document"
    form_class = DocumentForm
    success_url = reverse_lazy("documents:document_list")

    def get_queryset(self):
        return Document.objects.viewable_by(self.request.user)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["request"] = self.request
        return kwargs


class DocumentCreateView(DocumentUpdateView):
    permission_required = "documents.add_document"
    accept_object_perms = False

    def get_object(self, queryset=None):
        return None


class DocumentDeleteView(CustomPermissionRequiredMixin, DeleteView):
    # Django's own DELETE handler would remove the row without the checks in form_valid.
    http_method_names = ["get", "post", "head", "options"]
    permission_required = "documents.delete_document"
    success_url = reverse_lazy("documents:document_list")

    def get_queryset(self):
        return Document.objects.viewable_by(self.request.user)

    def form_valid(self, form):
        try:
            self.object.delete_orphan(self.request.user)
        except ValidationError as error:
            form.add_error(None, error)
            return self.form_invalid(form)
        return HttpResponseRedirect(self.success_url)
