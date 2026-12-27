import ast
import re
from importlib.metadata import entry_points
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings
from django.utils import translation
from guardian.shortcuts import assign_perm

import ephios_documents
from ephios.core.models import Event, EventType, UserProfile
from ephios.core.signals import HTML_EVENT_INFO, event_forms, insert_html, nav_link
from ephios.modellogging.log import LOGGED_MODELS
from ephios.modellogging.models import LogEntry
from ephios_documents.forms import AttachedDocumentForm
from ephios_documents.models import Document, DocumentLink, DocumentLinkLogRecorder
from tests.conftest import only


def upload(name):
    return SimpleUploadedFile(name, b"contents")


def rendered(entry):
    with translation.override("en"):
        html = render_to_string("modellogging/logentry.html", {"log": entry})
    return " ".join(re.sub(r"/\d+(?=[/-])", "/N", html).split())


class DocumentsStandsAloneTests(TestCase):
    def test_documents_uses_pure_stock_ephios_idioms_with_no_workarounds(self):
        others = {
            plugin.value.removesuffix(".apps.PluginApp")
            for plugin in entry_points(group="ephios.plugins")
        } - {"ephios_documents"}
        forbidden_prefixes = (
            "ephios.lrkh",
            "ephios.plugins.",
            "ephios.extra.fields",
            *others,
        )
        labels = {module.rsplit(".", 1)[-1] for module in others}
        package = Path(ephios_documents.__file__).parent
        self.assertFalse((package / "_compat.py").exists())
        self.assertFalse((package / "static" / "documents" / "multipart_form.js").exists())
        self.assertFalse((package / "templates" / "documents" / "attached_document_form.html").exists())
        for path in package.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            imported = []
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    imported.append(node.module or "")
                elif isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
            with self.subTest(path=path.name):
                self.assertEqual(
                    [name for name in imported if name.startswith(forbidden_prefixes)],
                    [],
                )
                for token in ("_compat", "event_copy", "multipart_form.js"):
                    self.assertNotIn(token, source)
        for path in package.rglob("*.html"):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("lrkh/", text)
                self.assertNotIn("multipart_form.js", text)
                self.assertEqual([label for label in labels if f'"{label}:' in text], [])


@override_settings(SECURE_SSL_REDIRECT=False, ALLOWED_HOSTS=["testserver"])
class AttachmentsWithoutTheDocumentsPluginTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=directory.name))
        self.user = UserProfile.objects.create(
            email="files-off@example.test", display_name="Files off", is_superuser=True
        )
        self.event = Event.all_objects.create(
            title="Standalone target",
            location="Station",
            type=EventType.objects.create(title="Exercise"),
        )
        assign_perm("core.view_event", self.user, self.event)
        assign_perm("core.change_event", self.user, self.event)
        self.client.force_login(self.user)
        # Disable ephios_documents in enabled_plugins to verify direct model/form/view usage
        # remains functional while plugin signals stay inactive.
        self.enterContext(only())

    def test_plugin_signals_are_inactive_when_disabled(self):
        request = RequestFactory().get("/")
        request.user = self.user
        request.resolver_match = None
        self.assertEqual(
            [
                f
                for __, resp in event_forms.send(sender=None, event=self.event, request=request)
                for f in resp
                if isinstance(f, AttachedDocumentForm)
            ],
            [],
        )
        self.assertEqual(
            [
                item
                for __, resp in nav_link.send(sender=None, request=request)
                for item in resp
                if "files" in str(item["url"])
            ],
            [],
        )
        self.assertEqual(
            "".join(
                resp
                for __, resp in insert_html.send(
                    sender=HTML_EVENT_INFO, request=request, event=self.event
                )
            ),
            "",
        )

    def test_direct_attachments_and_downloads_still_work_when_plugin_disabled(self):
        request = RequestFactory().post("/")
        request.user = self.user
        document = Document.objects.upload(self.user, upload("plan.txt"))
        form = AttachedDocumentForm(
            {"documents-documents": [document.pk]},
            target=self.event,
            request=request,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        link = DocumentLink.objects.attached_to(self.event).get()
        response = self.client.get(link.document.get_absolute_url())
        try:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), b"contents")
        finally:
            response.close()


class AttachedFilesHistoryTests(TestCase):
    LINK = '<a class="log-absolute-url" href="/files/N/download/">'

    def test_document_model_logging_works_with_stock_modellogging(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=directory.name))
        user = UserProfile.objects.create(
            email="logger@example.test", display_name="Logger", is_superuser=True
        )
        doc = Document.objects.upload(user, upload("notes.txt"), title="Initial notes")
        doc = Document.objects.get(pk=doc.pk)
        doc.title = "Updated notes"
        doc.save(update_fields=["title", "updated_at"])
        doc = Document.objects.get(pk=doc.pk)
        with self.captureOnCommitCallbacks(execute=True):
            doc.delete()

        entries = [
            rendered(entry)
            for entry in LogEntry.objects.filter(content_type__model="document").order_by("pk")
        ]
        self.assertEqual(len(entries), 3)
        self.assertIn("Initial notes", entries[0])
        self.assertIn("Initial notes → Updated notes", entries[1])
        self.assertIn("was deleted.", entries[2])

    def test_document_link_log_recorder_and_dont_log_work_with_stock_modellogging(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=directory.name))
        user = UserProfile.objects.create(
            email="probe@example.test", display_name="Probe", is_superuser=True
        )

        # Register DocumentLinkLogRecorder on Event's ModelFieldsLogConfig (the exact pattern
        # carrying models use to log attachment additions, removals, and deletions).
        class FakeGenericRelationField:
            def related_query_name(self):
                return "event"

        orig_initial = LOGGED_MODELS[Event].initial_recorders_func

        def with_doc_recorder(instance):
            recorders = list(orig_initial(instance)) if orig_initial else []
            recorders.append(DocumentLinkLogRecorder(FakeGenericRelationField()))
            return recorders

        with patch.object(LOGGED_MODELS[Event], "initial_recorders_func", with_doc_recorder):
            event = Event.all_objects.create(
                title="Exercise", location="Station", type=EventType.objects.create(title="T")
            )
            event = Event.all_objects.get(pk=event.pk)
            a = Document.objects.upload(user, upload("a.txt"), target=event)
            b = Document.objects.upload(user, upload("b.txt"), target=event)
            a.links.get().remove(user)

            # DocumentLink itself is @dont_log and never creates its own LogEntry rows
            self.assertFalse(LogEntry.objects.filter(content_type__model="documentlink").exists())

            event_entries = [
                rendered(entry)
                for entry in LogEntry.objects.filter(content_type__model="event").order_by("pk")
            ]
            self.assertEqual(len(event_entries), 3)
            self.assertIn("was created.", event_entries[0])
            self.assertEqual(
                event_entries[1],
                (
                    'Event <a class="log-absolute-url" href="/events/N-exercise/">Exercise</a> was '
                    f"changed. <ul> <li> Documents added: {self.LINK}a.txt</a>, "
                    f"{self.LINK}b.txt</a> </li> </ul>"
                ),
            )
            self.assertEqual(
                event_entries[2],
                (
                    'Event <a class="log-absolute-url" href="/events/N-exercise/">Exercise</a> was '
                    f"changed. <ul> <li> Documents removed: {self.LINK}a.txt</a> </li> </ul>"
                ),
            )

            Event.all_objects.get(pk=event.pk).delete()

        delete_entry = LogEntry.objects.filter(
            content_type__model="event", action_type="delete"
        ).get()
        delete_html = rendered(delete_entry)
        self.assertIn("was deleted.", delete_html)
        self.assertIn(f"Documents: {self.LINK}b.txt</a>", delete_html)
        self.assertNotIn("a.txt", delete_html)
        self.assertEqual(b.links.count(), 0)
