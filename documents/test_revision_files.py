from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils.datastructures import MultiValueDict

from .forms import RevisionCorrectionForm
from .models import ApprovalRoute, ApprovalTask, Attachment, Document, DocumentApprover, DocumentType, RevisionRequest
from .services import (
    create_document_attachment, resubmit_parallel_approval, resubmit_sequential_approval,
    return_for_revision, start_approval,
)


class RevisionFilesTests(TestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        media_override = override_settings(MEDIA_ROOT=self.media.name)
        media_override.enable()
        self.addCleanup(media_override.disable)
        self.author = User.objects.create_user("revision_author")
        self.approver = User.objects.create_user("revision_approver")
        self.second = User.objects.create_user("revision_second")
        self.outsider = User.objects.create_user("revision_outsider")
        self.kind = DocumentType.objects.create(name="Тестовый договор", code="RF")

    @staticmethod
    def upload(name="updated.txt", content=b"Updated contract"):
        return SimpleUploadedFile(name, content)

    def make_document(self, parallel=True):
        document = Document.objects.create(
            document_type=self.kind, author=self.author, responsible=self.author,
            title="Замена договора и приложения", approval_route_type=(
                ApprovalRoute.PARALLEL if parallel else ApprovalRoute.SEQUENTIAL
            ),
        )
        DocumentApprover.objects.create(document=document, approver=self.approver, order=1)
        for name in ("contract.txt", "appendix-1.txt", "appendix-2.txt"):
            create_document_attachment(document, self.author, self.upload(name))
        start_approval(document, self.author)
        return_for_revision(document.approval_tasks.get(status=ApprovalTask.PENDING), self.approver, comment="Исправить договор и приложение 1")
        document.refresh_from_db()
        return document

    def resubmit(self, document, files=None, replacements=None):
        if document.approval_route_type == ApprovalRoute.PARALLEL:
            return resubmit_parallel_approval(
                document, self.author, document.revision_requests.get(status=RevisionRequest.OPEN),
                "Исправлены условия и спецификация", files, replacements=replacements,
            )
        return resubmit_sequential_approval(
            document, self.author, "Исправлены условия и спецификация", files, replacements=replacements,
        )

    def test_both_routes_replace_multiple_files_keep_context_and_history(self):
        for parallel in (True, False):
            with self.subTest(parallel=parallel):
                document = self.make_document(parallel)
                originals = {item.original_name: item for item in document.attachments.all()}
                self.resubmit(document, replacements={
                    originals["contract.txt"].pk: self.upload("contract-v2.txt"),
                    originals["appendix-1.txt"].pk: self.upload("appendix-v2.txt"),
                })
                document.refresh_from_db()
                self.assertEqual(document.version, 2)
                self.assertEqual(document.status, Document.ON_APPROVAL)
                current = document.attachments.filter(replaced_by__isnull=True)
                self.assertEqual(set(current.values_list("original_name", flat=True)), {
                    "contract-v2.txt", "appendix-v2.txt", "appendix-2.txt",
                })
                self.assertEqual(document.attachments.count(), 5)
                self.assertTrue(all(Path(item.file.path).exists() for item in originals.values()))
                remark = document.revision_requests.get(status=RevisionRequest.RESOLVED)
                self.assertEqual(remark.resolution_attachments.count(), 2)
                self.assertTrue(all(item.document_version == 2 for item in remark.resolution_attachments.all()))
                self.assertEqual(current.get(original_name="appendix-2.txt").document_version, 1)
                self.client.force_login(self.author)
                response = self.client.get(f"/documents/{document.pk}/")
                self.assertEqual(len(response.context["current_attachments"]), 3)
                self.assertEqual(len(response.context["archived_attachments"]), 2)
                self.assertContains(response, "Вместо:")
                self.assertContains(response, "contract-v2.txt")

    def test_repeated_corrections_keep_exactly_three_current_files(self):
        document = self.make_document()
        for version in (2, 3, 4):
            current = document.attachments.filter(replaced_by__isnull=True).exclude(original_name="appendix-2.txt")
            self.resubmit(document, replacements={
                item.pk: self.upload(f"{item.pk}-v{version}.txt") for item in current
            })
            document.refresh_from_db()
            self.assertEqual(document.version, version)
            self.assertEqual(document.attachments.filter(replaced_by__isnull=True).count(), 3)
            if version < 4:
                return_for_revision(document.approval_tasks.get(status=ApprovalTask.PENDING), self.approver, comment="Повторная корректировка")
                document.refresh_from_db()
        self.assertEqual(document.attachments.count(), 9)
        self.assertEqual(document.revision_requests.filter(status=RevisionRequest.RESOLVED).count(), 3)

    def test_form_and_http_support_replacements_and_multiple_additional_files(self):
        document = self.make_document()
        old = document.attachments.get(original_name="contract.txt")
        self.client.force_login(self.author)
        response = self.client.post(f"/documents/{document.pk}/resubmit/", {
            "revision_request_id": document.revision_requests.get().pk,
            "corrections": "Обновлены договор и приложения",
            "replace_attachments": [old.pk], f"replacement_{old.pk}": self.upload("contract-v2.txt"),
            "file": [self.upload("new-1.txt"), self.upload("new-2.txt")],
        })
        self.assertEqual(response.status_code, 302)
        document.refresh_from_db()
        self.assertEqual(document.version, 2)
        self.assertEqual(document.revision_requests.get().resolution_attachments.count(), 3)
        self.assertEqual(document.attachments.filter(replaced_by__isnull=True).count(), 5)

    def test_missing_selected_file_and_unselected_upload_are_rejected(self):
        document = self.make_document(False)
        old = document.attachments.first()
        self.client.force_login(self.author)
        for payload in (
            {"replace_attachments": [old.pk]},
            {f"replacement_{old.pk}": self.upload()},
            {"file": [self.upload("ok.txt"), self.upload("empty.txt", b"")]},
        ):
            response = self.client.post(f"/documents/{document.pk}/resubmit/", {"corrections": "Правки", **payload})
            self.assertEqual(response.status_code, 302)
            document.refresh_from_db()
            self.assertEqual(document.version, 1)
            self.assertEqual(document.attachments.count(), 3)

    def test_foreign_stale_and_oversized_replacements_do_not_mutate_document(self):
        document = self.make_document()
        another = self.make_document()
        old = document.attachments.first()
        with self.assertRaises(ValueError):
            self.resubmit(document, replacements={another.attachments.first().pk: self.upload()})
        with override_settings(MAX_UPLOAD_SIZE=3), self.assertRaises(ValueError):
            self.resubmit(document, replacements={old.pk: self.upload()})
        document.refresh_from_db()
        self.assertEqual(document.version, 1)
        self.resubmit(document, replacements={old.pk: self.upload()})
        return_for_revision(document.approval_tasks.get(status=ApprovalTask.PENDING), self.approver, comment="Ещё правки")
        document.refresh_from_db()
        with self.assertRaises(ValueError):
            self.resubmit(document, replacements={old.pk: self.upload()})
        document.refresh_from_db()
        self.assertEqual(document.version, 2)
        self.assertEqual(document.attachments.filter(replaced_by__isnull=True).count(), 3)

    def test_history_files_are_downloadable_but_not_deletable(self):
        document = self.make_document()
        old = document.attachments.first()
        self.resubmit(document, replacements={old.pk: self.upload()})
        old.refresh_from_db()
        self.client.force_login(self.author)
        for attachment_id in (old.pk, old.replaced_by_id):
            response = self.client.get(f"/documents/{document.pk}/attachments/{attachment_id}/download/")
            self.assertEqual(response.status_code, 200)
            response.close()
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(f"/documents/{document.pk}/attachments/{old.pk}/download/").status_code, 404)
        self.author.is_superuser = True
        self.author.save()
        self.client.force_login(self.author)
        for attachment_id in (old.pk, old.replaced_by_id):
            self.client.post(f"/documents/{document.pk}/attachments/{attachment_id}/delete/")
            self.assertTrue(Attachment.objects.filter(pk=attachment_id).exists())

    def test_storage_failure_rolls_back_version_and_removes_partial_upload(self):
        document = self.make_document(False)
        old = list(document.attachments.all())
        paths = []

        def store(*args, **kwargs):
            if paths:
                raise OSError("Storage unavailable")
            attachment = create_document_attachment(*args, **kwargs)
            paths.append(attachment.file.path)
            return attachment

        with patch("documents.services.create_document_attachment", side_effect=store), self.assertRaises(OSError):
            self.resubmit(document, replacements={old[0].pk: self.upload("a.txt"), old[1].pk: self.upload("b.txt")})
        document.refresh_from_db()
        self.assertEqual(document.version, 1)
        self.assertEqual(document.status, Document.RETURNED)
        self.assertFalse(document.attachments.filter(replaced_by__isnull=False).exists())
        self.assertTrue(paths)
        self.assertFalse(Path(paths[0]).exists())

    def test_multiple_file_validation_checks_each_file(self):
        document = self.make_document()
        with override_settings(MAX_UPLOAD_SIZE=3):
            form = RevisionCorrectionForm(
                {"corrections": "Исправлено"},
                MultiValueDict({"file": [self.upload("small.txt", b"ok"), self.upload("large.txt", b"large")]}),
                document=document,
            )
            self.assertFalse(form.is_valid())
            self.assertIn("large.txt", str(form.errors["file"]))
        self.assertEqual(document.attachments.count(), 3)

    def test_two_parallel_remarks_cannot_replace_the_same_stale_attachment(self):
        document = self.make_document()
        first = document.revision_requests.get(status=RevisionRequest.OPEN)
        second_task = ApprovalTask.objects.create(document=document, approver=self.second, document_version=1)
        return_for_revision(second_task, self.second, comment="Другое замечание по тому же файлу")
        second = document.revision_requests.get(approval_task=second_task)
        old = document.attachments.first()
        resubmit_parallel_approval(document, self.author, first, "Первое исправление", [],
                                   replacements={old.pk: self.upload("v2.txt")})
        with self.assertRaises(ValueError):
            resubmit_parallel_approval(document, self.author, second, "Ответ из устаревшей вкладки", [],
                                       replacements={old.pk: self.upload("stale.txt")})
        document.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(document.version, 2)
        self.assertEqual(second.status, RevisionRequest.OPEN)
        old.refresh_from_db()
        resubmit_parallel_approval(document, self.author, second, "Второе исправление", [],
                                   replacements={old.replaced_by_id: self.upload("v3.txt")})
        document.refresh_from_db()
        self.assertEqual(document.version, 3)
        self.assertEqual(document.attachments.filter(replaced_by__isnull=True).count(), 3)
