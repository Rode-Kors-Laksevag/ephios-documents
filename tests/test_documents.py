from datetime import timedelta
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation
from guardian.shortcuts import assign_perm, remove_perm

from ephios.core.models import Event, EventType, Shift, UserProfile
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
from ephios_documents._compat import get_usercontent_quota
from ephios_documents.forms import AttachedDocumentForm, DocumentForm, validate_uploads
from ephios_documents.models import MAX_FILE_SIZE, Document, DocumentLink
from ephios_documents.signals import copy_event_documents
from tests.conftest import enable_plugins


class AttachmentPermissionTests(TestCase):
    def setUp(self):
        enable_plugins(self)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings_override = override_settings(
            MEDIA_ROOT=directory.name,
            SECURE_SSL_REDIRECT=False,
            ALLOWED_HOSTS=["testserver"],
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.user = UserProfile.objects.create(email="attachment-reader@example.test")
        self.other = UserProfile.objects.create(email="attachment-owner@example.test")
        self.event_type = EventType.objects.create(title="Exercise")
        self.client.force_login(self.user)
        self.documents = []

    def attach(self, target):
        name = f"attachment-{len(self.documents)}.txt"
        document = Document.objects.create(
            title=name,
            filename=name,
            file=SimpleUploadedFile(name, b"Private contents"),
            uploader=self.other,
        )
        DocumentLink.objects.create(document=document, target=target)
        self.documents.append(document)
        return document

    def assert_downloads(self, *permitted):
        user = UserProfile.objects.get(pk=self.user.pk)
        self.assertCountEqual(Document.objects.viewable_by(user), permitted)
        for document in self.documents:
            response = self.client.get(document.get_absolute_url())
            try:
                self.assertEqual(response.status_code, 200 if document in permitted else 404)
                if document in permitted:
                    self.assertEqual(response["Cache-Control"], "private, no-store")
                    self.assertEqual(b"".join(response.streaming_content), b"Private contents")
            finally:
                response.close()

    def test_event_and_shift_attachments_follow_event_grants_and_revocation(self):
        event = Event.all_objects.create(title="Drill", location="Station", type=self.event_type)
        other_event = Event.all_objects.create(
            title="Other drill", location="Station", type=self.event_type
        )
        now = timezone.now()
        shift = Shift.objects.create(
            event=event,
            meeting_time=now,
            start_time=now,
            end_time=now + timedelta(hours=2),
            signup_flow_slug="instant_confirmation",
            structure_slug="uniform",
        )
        event_doc = self.attach(event)
        shift_doc = self.attach(shift)
        self.attach(other_event)

        self.assert_downloads()
        assign_perm("core.change_event", self.user, event)
        self.assertTrue(Document.objects.may_change_target(self.user, event))
        self.assertTrue(Document.objects.may_change_target(self.user, shift))
        self.assertFalse(Document.objects.may_change_target(self.user, other_event))
        # change_event alone does not grant view_event
        self.assert_downloads()

        assign_perm("core.view_event", self.user, event)
        self.assert_downloads(event_doc, shift_doc)

        remove_perm("core.view_event", self.user, event)
        self.assert_downloads()

    def test_carrying_model_attachments_follow_model_grants_and_revocation(self):
        # Verify the generic carrying_models() hook works for any model providing
        # viewable_by(user) on its default manager and may_change(user) on instances.
        allowed_view = set()
        allowed_change = set()
        target_a = EventType.objects.create(title="Kit A")
        target_b = EventType.objects.create(title="Kit B")
        doc_a = self.attach(target_a)
        doc_b = self.attach(target_b)

        def viewable_by(user):
            if user.pk in allowed_view:
                return EventType.objects.filter(pk__in=[target_a.pk, target_b.pk])
            return EventType.objects.none()

        with (
            patch("ephios_documents.models.carrying_models", return_value=(EventType,)),
            patch.object(EventType._default_manager, "viewable_by", viewable_by, create=True),
            patch.object(
                EventType, "may_change", lambda self_obj, user: user.pk in allowed_change, create=True
            ),
        ):
            allowed_change.add(self.user.pk)
            self.assertTrue(Document.objects.may_change_target(self.user, target_a))
            self.assert_downloads()

            allowed_view.add(self.user.pk)
            self.assert_downloads(doc_a, doc_b)

            allowed_view.remove(self.user.pk)
            self.assert_downloads()

    def test_shared_file_edit_requires_every_attached_records_own_permission(self):
        first = Event.all_objects.create(title="First", location="Station", type=self.event_type)
        second = Event.all_objects.create(title="Second", location="Station", type=self.event_type)
        document = self.attach(first)
        DocumentLink.objects.create(document=document, target=second)
        assign_perm("documents.change_document", self.user)
        assign_perm("core.change_event", self.user, first)
        assign_perm("core.view_event", self.user, first)
        assign_perm("core.view_event", self.user, second)

        def form():
            return DocumentForm(
                {"title": "Shared instructions"},
                instance=Document.objects.get(pk=document.pk),
                request=SimpleNamespace(user=UserProfile.objects.get(pk=self.user.pk)),
            )

        refused = form()
        self.assertTrue(refused.is_valid(), refused.errors)
        with self.assertRaises(PermissionDenied):
            refused.save()
        document.refresh_from_db()
        self.assertNotEqual(document.title, "Shared instructions")

        assign_perm("core.change_event", self.user, second)
        allowed = form()
        self.assertTrue(allowed.is_valid(), allowed.errors)
        allowed.save()
        document.refresh_from_db()
        self.assertEqual(document.title, "Shared instructions")
        self.assertEqual(document.links.count(), 2)

    def test_inactive_and_anonymous_users_cannot_read_attached_or_orphan_files(self):
        event = Event.all_objects.create(title="Secret", location="Station", type=self.event_type)
        self.attach(event)
        Document.objects.create(
            title="Draft", filename="draft.txt", file="draft.txt", uploader=self.user
        )
        assign_perm("core.view_event", self.user, event)
        assign_perm("core.change_event", self.user, event)
        assign_perm("documents.delete_document", self.user)
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertFalse(Document.objects.viewable_by(self.user).exists())
        self.assertFalse(Document.objects.viewable_by(AnonymousUser()).exists())
        self.assertFalse(Document.objects.may_change_target(self.user, event))
        self.assertFalse(Document.objects.may_change_target(AnonymousUser(), event))


class EventDocumentIntegrationTests(TestCase):
    def setUp(self):
        enable_plugins(self)
        self.user = UserProfile.objects.create(email="planner@example.test", display_name="Planner")
        self.other = UserProfile.objects.create(
            email="outsider@example.test", display_name="Outsider"
        )
        self.event = Event.all_objects.create(
            title="Draft exercise",
            location="Station",
            type=EventType.objects.create(title="Exercise"),
        )
        assign_perm("core.change_event", self.user, self.event)
        assign_perm("core.view_event", self.user, self.event)

    def create_shift(self):
        now = timezone.now()
        return Shift.objects.create(
            event=self.event,
            meeting_time=now,
            start_time=now,
            end_time=now + timedelta(hours=2),
            signup_flow_slug="instant_confirmation",
            structure_slug="uniform",
        )

    def test_draft_event_permission_uses_unfiltered_record_lookup(self):
        self.assertFalse(Event.objects.filter(pk=self.event.pk).exists())
        self.assertTrue(self.user.has_perm("core.change_event", self.event))
        self.assertFalse(self.other.has_perm("core.change_event", self.event))

    def test_shift_upload_follows_event_visibility_and_unlink_drops_the_file(self):
        shift = self.create_shift()
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            form = AttachedDocumentForm(
                {},
                {"documents-upload": SimpleUploadedFile("briefing.txt", b"briefing")},
                target=shift,
                request=SimpleNamespace(user=self.user),
            )
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            link = DocumentLink.objects.attached_to(shift).get()
            document = link.document
            self.assertEqual(link.target, shift)
            self.assertTrue(Document.objects.viewable_by(self.user).filter(pk=document.pk).exists())
            self.assertFalse(
                Document.objects.viewable_by(self.other).filter(pk=document.pk).exists()
            )
            clear = AttachedDocumentForm({}, target=shift, request=SimpleNamespace(user=self.user))
            self.assertTrue(clear.is_valid(), clear.errors)
            with self.captureOnCommitCallbacks(execute=True):
                clear.save()
            self.assertFalse(DocumentLink.objects.filter(pk=link.pk).exists())
            self.assertFalse(Document.objects.filter(pk=document.pk).exists())
            self.assertFalse(document.file.storage.exists(document.file.name))

    def test_a_form_offers_only_the_files_its_own_record_carries(self):
        shift = self.create_shift()
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            elsewhere = Document.objects.upload(
                self.user, SimpleUploadedFile("event.txt", b"event"), target=self.event
            )
            carried = Document.objects.upload(
                self.user, SimpleUploadedFile("shift.txt", b"shift"), target=shift
            )
            form = AttachedDocumentForm({}, target=shift, request=SimpleNamespace(user=self.user))
            self.assertEqual(list(form.fields["documents"].queryset), [carried])
            self.assertTrue(
                Document.objects.viewable_by(self.user).filter(pk=elsewhere.pk).exists()
            )
            naming_it = AttachedDocumentForm(
                {"documents-documents": [elsewhere.pk]},
                target=shift,
                request=SimpleNamespace(user=self.user),
            )
            self.assertFalse(naming_it.is_valid())
            self.assertFalse(
                DocumentLink.objects.attached_to(shift).filter(document=elsewhere).exists()
            )

    @override_settings(SECURE_SSL_REDIRECT=False, ALLOWED_HOSTS=["testserver"])
    def test_download_and_metadata_follow_targets_and_shared_unlink_keeps_file(self):
        second = Event.all_objects.create(title="Second exercise", type=self.event.type)
        assign_perm("core.view_event", self.user, second)
        assign_perm("core.change_event", self.user, second)
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            document = Document.objects.upload(
                self.user,
                SimpleUploadedFile("shared.txt", b"private briefing"),
                target=self.event,
            )
            document.attach_to(self.user, second)
            self.client.force_login(self.other)
            self.assertEqual(self.client.get(document.get_absolute_url()).status_code, 404)
            self.assertEqual(self.client.get(f"/files/{document.pk}/").status_code, 404)
            self.client.force_login(self.user)
            response = self.client.get(document.get_absolute_url())
            self.assertEqual(b"".join(response.streaming_content), b"private briefing")
            response.close()
            document.links.attached_to(self.event).get().remove(self.user)
            self.assertEqual(document.links.count(), 1)
            self.assertTrue(document.file.storage.exists(document.file.name))
            response = self.client.get(document.get_absolute_url())
            self.assertEqual(response.status_code, 200)
            response.close()

    def test_title_only_edit_does_not_charge_the_existing_file_against_free_quota(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(MEDIA_ROOT=directory, GET_USERCONTENT_QUOTA=lambda: (8, 0)),
        ):
            document = Document.objects.upload(
                self.user, SimpleUploadedFile("briefing.txt", b"briefing"), target=self.event
            )
            form = DocumentForm(
                {"title": "Renamed briefing"},
                instance=document,
                request=SimpleNamespace(user=self.user),
            )
            self.assertTrue(form.is_valid(), form.errors)

    def test_change_permission_can_replace_a_file_without_add_permission(self):
        assign_perm("documents.change_document", self.user)
        self.assertFalse(self.user.has_perm("documents.add_document"))
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            original = Document.objects.upload(
                self.user, SimpleUploadedFile("briefing.txt", b"before"), target=self.event
            )
            form = DocumentForm(
                {"title": "Revised briefing"},
                {"file": SimpleUploadedFile("briefing.txt", b"after")},
                instance=original,
                request=SimpleNamespace(user=self.user),
            )
            self.assertTrue(form.is_valid(), form.errors)
            replacement = form.save()

            self.assertNotEqual(replacement.pk, original.pk)
            self.assertEqual(Document.objects.count(), 2)
            self.assertEqual(
                DocumentLink.objects.attached_to(self.event).get().document, replacement
            )

    @override_settings(SECURE_SSL_REDIRECT=False, ALLOWED_HOSTS=["testserver"])
    def test_the_file_list_shows_only_visible_files_and_deleting_says_so(self):
        with (
            TemporaryDirectory() as directory,
            override_settings(MEDIA_ROOT=directory),
            translation.override("en"),
        ):
            carried = Document.objects.upload(
                self.user, SimpleUploadedFile("briefing.txt", b"briefing"), target=self.event
            )
            Document.objects.create(
                title="Hidden", filename="hidden.txt", file="hidden.txt", uploader=self.other
            )
            Document.objects.create(
                title="Picture",
                filename="picture.webp",
                file="picture.webp",
                uploader=self.user,
                embedded=True,
            )
            self.client.force_login(self.user)
            self.assertEqual(self.client.get(reverse("documents:document_list")).status_code, 403)
            assign_perm("documents.add_document", self.user)
            response = self.client.get(reverse("documents:document_list"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(list(response.context["document_list"]), [carried])
            self.assertRegex(
                self.client.get(reverse("documents:document_create")).content.decode(),
                r'(?s)<a [^>]*>Back</a>\s*<input type="submit" class="btn btn-primary float-end"',
            )
            draft = Document.objects.upload(
                UserProfile.objects.get(pk=self.user.pk),
                SimpleUploadedFile("draft.txt", b"draft"),
            )
            assign_perm("documents.delete_document", self.user)
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("documents:document_delete", args=[draft.pk]), follow=True
                )
            self.assertRedirects(response, reverse("documents:document_list"))
            self.assertFalse(Document.objects.filter(pk=draft.pk).exists())
            self.assertFalse(draft.file.storage.exists(draft.file.name))

    @override_settings(SECURE_SSL_REDIRECT=False, ALLOWED_HOSTS=["testserver"])
    def test_deleting_linked_document_via_view_is_refused(self):
        assign_perm("documents.delete_document", self.user)
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            carried = Document.objects.upload(
                self.user, SimpleUploadedFile("linked.txt", b"linked"), target=self.event
            )
            self.client.force_login(self.user)
            response = self.client.post(reverse("documents:document_delete", args=[carried.pk]))
            self.assertEqual(response.status_code, 200)
            self.assertTrue(Document.objects.filter(pk=carried.pk).exists())
            self.assertTrue(carried.file.storage.exists(carried.file.name))

    def test_upload_size_quota_and_fallback(self):
        oversized = SimpleNamespace(size=MAX_FILE_SIZE + 1)
        with self.assertRaises(ValidationError):
            validate_uploads([oversized])

        with override_settings(GET_USERCONTENT_QUOTA=lambda: (0, 5)):
            with self.assertRaises(ValidationError):
                validate_uploads([SimpleUploadedFile("too-big.txt", b"123456")])

        with TemporaryDirectory() as directory, override_settings(
            MEDIA_ROOT=directory, GET_USERCONTENT_QUOTA=None
        ):
            used, free = get_usercontent_quota()
            self.assertEqual(used, 0)
            self.assertGreater(free, 0)

    def test_shift_copy_shares_links_and_delete_unlinks(self):
        shift = self.create_shift()
        copy_shift = self.create_shift()
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            doc = Document.objects.upload(
                self.user, SimpleUploadedFile("plan.txt", b"plan"), target=shift
            )
            shift_copy.send(sender=None, shift=shift, copies=[copy_shift])
            self.assertTrue(DocumentLink.objects.attached_to(copy_shift).filter(document=doc).exists())

            # Deleting the original shift drops its link while keeping the document for the copy.
            shift.delete()
            self.assertFalse(DocumentLink.objects.attached_to(shift).exists())
            self.assertTrue(DocumentLink.objects.attached_to(copy_shift).filter(document=doc).exists())

            # Deleting the event unlinks event attachments too.
            event_doc = Document.objects.upload(
                self.user, SimpleUploadedFile("ev.txt", b"ev"), target=self.event
            )
            self.assertTrue(
                DocumentLink.objects.attached_to(self.event).filter(document=event_doc).exists()
            )
            self.event.delete()
            self.assertFalse(DocumentLink.objects.attached_to(self.event).exists())

    def test_signals_nav_html_forms_permissions_and_copy_event_documents(self):
        shift = self.create_shift()
        factory = RequestFactory()
        request = factory.get("/")
        request.user = self.user
        request.resolver_match = None

        # nav_link hidden without document perms, visible with any document perm
        links = [item for __, resp in nav_link.send(sender=None, request=request) for item in resp]
        self.assertFalse(any(str(item["url"]) == reverse("documents:document_list") for item in links))

        assign_perm("documents.add_document", self.user)
        request.user = UserProfile.objects.get(pk=self.user.pk)
        links = [item for __, resp in nav_link.send(sender=None, request=request) for item in resp]
        self.assertTrue(any(str(item["url"]) == reverse("documents:document_list") for item in links))

        # register_group_permission_fields returns document_change
        perm_fields = {
            name: field
            for __, resp in register_group_permission_fields.send(sender=None)
            for name, field in resp
        }
        self.assertIn("document_change", perm_fields)
        self.assertEqual(
            perm_fields["document_change"].permission_set,
            [
                "documents.add_document",
                "documents.change_document",
                "documents.delete_document",
            ],
        )

        # event_forms and shift_forms return AttachedDocumentForm
        ev_forms = [f for __, resp in event_forms.send(sender=None, event=self.event, request=request) for f in resp]
        self.assertTrue(any(isinstance(f, AttachedDocumentForm) for f in ev_forms))
        sh_forms = [f for __, resp in shift_forms.send(sender=None, shift=shift, request=request) for f in resp]
        self.assertTrue(any(isinstance(f, AttachedDocumentForm) for f in sh_forms))

        # insert_html for event and shift info + copy_event_documents helper
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            event_doc = Document.objects.upload(
                self.user, SimpleUploadedFile("ev_info.txt", b"info"), target=self.event
            )
            shift_doc = Document.objects.upload(
                self.user, SimpleUploadedFile("sh_info.txt", b"info"), target=shift
            )
            ev_html = "".join(
                resp
                for __, resp in insert_html.send(
                    sender=HTML_EVENT_INFO, request=request, event=self.event
                )
            )
            self.assertIn(event_doc.get_absolute_url(), ev_html)

            sh_html = "".join(
                resp
                for __, resp in insert_html.send(
                    sender=HTML_SHIFT_INFO, request=request, shift=shift
                )
            )
            self.assertIn(shift_doc.get_absolute_url(), sh_html)

            copied_event = Event.all_objects.create(
                title="Copied exercise", location="Station", type=self.event.type
            )
            assign_perm("core.change_event", self.user, copied_event)
            copy_event_documents(
                sender=None, event=self.event, copy=copied_event, request=request
            )
            self.assertTrue(
                DocumentLink.objects.attached_to(copied_event).filter(document=event_doc).exists()
            )
