from django.urls import path

from ephios_documents.views import (
    DocumentCreateView,
    DocumentDeleteView,
    DocumentListView,
    DocumentUpdateView,
    DocumentView,
)

app_name = "documents"
urlpatterns = [
    path("files/<int:pk>/download/", DocumentView.as_view(), name="document_detail"),
    path("files/", DocumentListView.as_view(), name="document_list"),
    path("files/create/", DocumentCreateView.as_view(), name="document_create"),
    path(
        "files/<int:pk>/edit/",
        DocumentUpdateView.as_view(),
        name="document_edit",
    ),
    path(
        "files/<int:pk>/delete/",
        DocumentDeleteView.as_view(),
        name="document_delete",
    ),
]
