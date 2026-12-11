from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models.deletion import RestrictedError
from django.test import TestCase, override_settings
from django.urls import reverse

from .attachment_management import manage_attachment
from .models import Attachment, ApprovalTask, AuditLog, Document, DocumentType, RevisionRequest
from .services import create_document_attachment


class DocumentDeletionTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = override_settings(MEDIA_ROOT=self.temp.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.admin = User.objects.create_superuser("document_delete_admin", password="test")
        self.employee = User.objects.create_user("document_delete_employee")
        kind = DocumentType.objects.create(name="Тест удаления", code="DEL")
        self.document = Document.objects.create(document_type=kind, title="Тестовый документ", author=self.employee)
        self.old = create_document_attachment(self.document, self.employee, SimpleUploadedFile("old.txt", b"old"))
        self.new = create_document_attachment(self.document, self.employee, SimpleUploadedFile("new.txt", b"new"))
        self.old.replaced_by = self.new
        self.old.save()
        task = ApprovalTask.objects.create(document=self.document, approver=self.employee)
        self.remark = RevisionRequest.objects.create(
            document=self.document, approval_task=task, requested_by=self.employee,
            comment="Исправить", resolution_attachment=self.new, status=RevisionRequest.RESOLVED,
        )
        self.remark.resolution_attachments.add(self.new)
        self.client.force_login(self.admin)
        self.url = reverse("admin:documents_document_delete", args=[self.document.pk])

    def test_superuser_can_delete_document_with_replaced_attachments(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["protected"])
        self.assertFalse(response.context["perms_lacking"])
        paths = [self.old.file.path, self.new.file.path]
        number = self.document.system_number
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Document.objects.filter(pk=self.document.pk).exists())
        self.assertFalse(Attachment.objects.filter(document_id=self.document.pk).exists())
        self.assertFalse(RevisionRequest.objects.filter(pk=self.remark.pk).exists())
        self.assertTrue(all(not Path(path).exists() for path in paths))
        self.assertTrue(AuditLog.objects.filter(user=self.admin, document__isnull=True, message__contains=number).exists())

    def test_document_can_be_deleted_after_file_bytes_were_purged(self):
        with self.captureOnCommitCallbacks(execute=True):
            manage_attachment(self.admin, self.new.pk, "purge", "Ошибочный тест")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Document.objects.filter(pk=self.document.pk).exists())

    def test_bulk_document_delete_cascades_revision_files(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("admin:documents_document_changelist"), {
                "action": "delete_selected", "_selected_action": [self.document.pk], "post": "yes",
            })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Document.objects.filter(pk=self.document.pk).exists())

    def test_deleting_single_referenced_file_stays_restricted(self):
        with transaction.atomic(), self.assertRaises(RestrictedError):
            self.new.delete()
        self.assertTrue(Attachment.objects.filter(pk=self.new.pk).exists())

    def test_no_deletion_without_confirmation_or_superuser_permissions(self):
        self.client.get(self.url)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())
        self.client.force_login(self.employee)
        self.client.post(self.url, {"post": "yes"})
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_reference_from_another_document_still_blocks_deletion(self):
        other = Document.objects.create(document_type=self.document.document_type, title="Другой документ", author=self.employee)
        external = create_document_attachment(other, self.employee, SimpleUploadedFile("external.txt", b"external"))
        external.replaced_by = self.new
        external.save()
        response = self.client.get(self.url)
        self.assertTrue(response.context["protected"])
        self.client.post(self.url, {"post": "yes"})
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())
        self.assertTrue(Path(self.new.file.path).exists())

    def test_rollback_keeps_document_and_physical_files(self):
        paths = [self.old.file.path, self.new.file.path]
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.client.post(self.url, {"post": "yes"})
                transaction.set_rollback(True)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())
        self.assertTrue(all(Path(path).exists() for path in paths))

    def test_storage_error_does_not_undo_document_deletion_and_is_logged(self):
        with patch.object(self.old.file.storage, "delete", side_effect=OSError("offline")):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(self.url, {"post": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Document.objects.filter(pk=self.document.pk).exists())
        self.assertTrue(AuditLog.objects.filter(document__isnull=True, message__contains="не удалось удалить из хранилища").exists())
