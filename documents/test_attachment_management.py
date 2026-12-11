from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .attachment_management import manage_attachment
from .forms import RevisionCorrectionForm
from .models import Attachment, ApprovalTask, AuditLog, Document, DocumentType, RevisionRequest
from .services import create_document_attachment


class AttachmentManagementTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = override_settings(MEDIA_ROOT=self.temp.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.admin = User.objects.create_superuser("file_admin", password="test")
        self.employee = User.objects.create_user("file_employee")
        self.staff = User.objects.create_user("file_staff", is_staff=True)
        self.staff.user_permissions.add(Permission.objects.get(codename="delete_attachment"))
        kind = DocumentType.objects.create(name="Файлы", code="FM")
        self.document = Document.objects.create(document_type=kind, author=self.employee, title="Проверка удаления")
        self.file = create_document_attachment(self.document, self.employee, SimpleUploadedFile("contract.txt", b"contract"))
        self.url = reverse("documents:attachment_manage", args=[self.document.pk, self.file.pk])

    def test_confirmation_and_reason_required_and_get_is_read_only(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        for payload in ({"operation": "purge"}, {"operation": "purge", "reason": "Ошибка"}):
            self.assertEqual(self.client.post(self.url, payload).status_code, 200)
        self.file.refresh_from_db()
        self.assertIsNone(self.file.hidden_at)
        self.assertTrue(Path(self.file.file.path).exists())

    def test_staff_with_delete_permission_and_employee_cannot_manage(self):
        for user in (self.employee, self.staff):
            with self.assertRaises(PermissionDenied):
                manage_attachment(user, self.file.pk, "purge", "Ошибка")
            self.client.force_login(user)
            self.assertEqual(self.client.post(self.url, {"operation": "purge", "reason": "Ошибка", "confirm": "on"}).status_code, 403)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin:documents_attachment_delete", args=[self.file.pk])).status_code, 403)

    def test_hide_restore_preserves_file_and_excludes_hidden_from_replacement(self):
        manage_attachment(self.admin, self.file.pk, "hide", "Ошибочное вложение")
        self.file.refresh_from_db()
        self.assertIsNotNone(self.file.hidden_at)
        self.assertTrue(Path(self.file.file.path).exists())
        self.assertFalse(RevisionCorrectionForm(document=self.document).current_attachments)
        self.client.force_login(self.employee)
        response = self.client.get(reverse("documents:detail", args=[self.document.pk]))
        self.assertEqual(response.context["current_attachments"], [])
        manage_attachment(self.admin, self.file.pk, "restore", "Проверено")
        self.file.refresh_from_db()
        self.assertIsNone(self.file.hidden_at)
        self.assertEqual(len(RevisionCorrectionForm(document=self.document).current_attachments), 1)
        self.assertTrue(AuditLog.objects.filter(user=self.admin, message__contains="Ошибочное вложение").exists())

    def test_purge_retains_revision_graph_but_removes_bytes_and_download_link(self):
        old = create_document_attachment(self.document, self.employee, SimpleUploadedFile("old.txt", b"old"))
        old.replaced_by = self.file
        old.save()
        task = ApprovalTask.objects.create(document=self.document, approver=self.employee)
        remark = RevisionRequest.objects.create(document=self.document, approval_task=task, requested_by=self.employee,
                                                 comment="Исправить", status=RevisionRequest.RESOLVED,
                                                 resolution_attachment=self.file)
        remark.resolution_attachments.add(self.file)
        path = self.file.file.path
        with self.captureOnCommitCallbacks(execute=True):
            manage_attachment(self.admin, self.file.pk, "purge", "Загружены неверные данные")
            self.assertTrue(Path(path).exists())
        self.file.refresh_from_db()
        old.refresh_from_db()
        self.assertFalse(Path(path).exists())
        self.assertIsNotNone(self.file.file_deleted_at)
        self.assertFalse(self.file.file)
        self.assertEqual(old.replaced_by_id, self.file.pk)
        self.assertEqual(remark.resolution_attachments.get(), self.file)
        self.client.force_login(self.employee)
        response = self.client.get(reverse("documents:detail", args=[self.document.pk]))
        self.assertContains(response, "файл удалён администратором")
        self.assertNotContains(response, f'href="/documents/{self.document.pk}/attachments/{self.file.pk}/download/"')
        self.assertEqual(self.client.get(reverse("documents:download_attachment", args=[self.document.pk, self.file.pk])).status_code, 404)

    def test_storage_error_keeps_recoverable_state_and_is_audited(self):
        with patch.object(self.file.file.storage, "delete", side_effect=OSError("offline")):
            with self.captureOnCommitCallbacks(execute=True):
                result = manage_attachment(self.admin, self.file.pk, "purge", "Ошибка файла")
        self.assertTrue(result["error"])
        self.file.refresh_from_db()
        self.assertIsNone(self.file.file_deleted_at)
        self.assertTrue(Path(self.file.file.path).exists())
        self.assertTrue(AuditLog.objects.filter(message__contains="Ошибка окончательного удаления").exists())

    def test_rollback_does_not_remove_bytes_and_admin_delete_opens_confirmation(self):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                manage_attachment(self.admin, self.file.pk, "purge", "Отменённая операция")
                transaction.set_rollback(True)
        self.file.refresh_from_db()
        self.assertIsNone(self.file.hidden_at)
        self.assertTrue(Path(self.file.file.path).exists())
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(reverse("admin:documents_attachment_delete", args=[self.file.pk])), self.url)
        self.assertEqual(self.client.post(self.url, {"operation": "hide", "reason": "Лишний файл", "confirm": "on"}).status_code, 302)
        self.file.refresh_from_db()
        self.assertIsNotNone(self.file.hidden_at)
