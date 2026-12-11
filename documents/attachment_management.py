from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .models import Attachment, AuditLog, Document
from .services import log_action


class AttachmentManagementForm(forms.Form):
    operation = forms.ChoiceField(label="Действие", widget=forms.RadioSelect, choices=[
        ("hide", "Скрыть из карточки, сохранив файл и историю"),
        ("restore", "Восстановить скрытый файл"),
        ("purge", "Окончательно удалить файл с диска"),
    ])
    reason = forms.CharField(label="Причина", max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))
    confirm = forms.BooleanField(label="Подтверждаю выполнение выбранного действия")


def manage_attachment(user, attachment_id, operation, reason, request=None):
    if not user.is_active or not user.is_superuser:
        raise PermissionDenied
    if operation not in ("hide", "restore", "purge") or not reason.strip() or len(reason) > 2000:
        raise ValidationError("Укажите действие и причину.")
    outcome = {"error": None}
    with transaction.atomic():
        initial = Attachment.objects.get(pk=attachment_id)
        document = Document.objects.select_for_update().get(pk=initial.document_id)
        attachment = Attachment.objects.select_for_update().get(pk=attachment_id)
        description = f"Вложение #{attachment.pk}: {attachment.original_name}, версия {attachment.document_version}, SHA-256 {attachment.content_hash}. Причина: {reason.strip()}"
        if operation == "restore":
            if attachment.file_deleted_at or not attachment.file:
                raise ValidationError("Окончательно удалённый файл восстановить нельзя.")
            attachment.hidden_at = None
            attachment.save(update_fields=["hidden_at", "updated_at"])
            log_action(user, document, AuditLog.UPDATE, f"Администратор восстановил файл. {description}", request)
        else:
            if attachment.file_deleted_at:
                raise ValidationError("Файл уже окончательно удалён.")
            attachment.hidden_at = timezone.now()
            attachment.save(update_fields=["hidden_at", "updated_at"])
            log_action(user, document, AuditLog.DELETE,
                       f"Администратор скрыл файл. {description}", request)
            if operation == "purge":
                storage, name, pk = attachment.file.storage, attachment.file.name, attachment.pk

                def purge_file():
                    # Delete bytes only after commit. Keep the record and revision relationships.
                    try:
                        if name:
                            storage.delete(name)
                    except Exception:
                        outcome["error"] = "Файл скрыт, но удалить его с диска не удалось. Проверьте хранилище и повторите действие."
                        log_action(user, document, AuditLog.UPDATE, f"Ошибка окончательного удаления. {description}", request)
                        return
                    Attachment.objects.filter(pk=pk).update(file="", file_deleted_at=timezone.now(), updated_at=timezone.now())
                    log_action(user, document, AuditLog.DELETE, f"Администратор окончательно удалил файл с диска. {description}", request)

                transaction.on_commit(purge_file)
    return outcome


@login_required
def attachment_manage(request, pk, attachment_id):
    if not request.user.is_active or not request.user.is_superuser:
        raise PermissionDenied
    attachment = get_object_or_404(Attachment.objects.select_related("document"), pk=attachment_id, document_id=pk)
    form = AttachmentManagementForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            result = manage_attachment(request.user, attachment.pk, form.cleaned_data["operation"], form.cleaned_data["reason"], request)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            if result["error"]:
                messages.error(request, result["error"])
            else:
                messages.success(request, "Действие администратора выполнено и записано в журнал.")
            return redirect("documents:detail", pk=pk)
    return render(request, "documents/attachment_manage.html", {"attachment": attachment, "form": form})
