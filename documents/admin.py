from django.contrib import admin, messages
from django.db import transaction
from django.utils.html import format_html
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from .services import log_action

from .models import (
    ApprovalRoute,
    ApprovalStep,
    ApprovalTask,
    Attachment,
    AuditLog,
    ContractKind,
    CorrespondenceDepartment,
    CorrespondenceRecord,
    CorrespondenceSequence,
    CustomFieldDefinition,
    Department,
    Document,
    DocumentApprover,
    DocumentComment,
    DocumentPurpose,
    DocumentType,
    EmailDelivery,
    Notification,
    PasswordResetRequest,
    RevisionRequest,
    UserProfile,
    PlanningPeriod,
    EmployeePlan,
    PlanTask,
)


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "manager", "is_active"]
    search_fields = ["name", "code"]
    list_filter = ["is_active"]


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "patronymic", "department", "position", "is_general_director", "participates_in_planning", "phone"]
    search_fields = ["user__username", "user__first_name", "user__last_name", "patronymic", "position"]
    list_filter = ["department", "is_general_director", "participates_in_planning"]


class PlanningReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PlanningPeriod)
class PlanningPeriodAdmin(PlanningReadOnlyAdmin):
    list_display = ["month", "year", "original_deadline", "deadline", "order_generated_at"]


@admin.register(EmployeePlan)
class EmployeePlanAdmin(PlanningReadOnlyAdmin):
    list_display = ["full_name", "period", "department_name", "submitted_at", "submitted_late"]
    list_filter = ["period", "submitted_late"]
    search_fields = ["full_name", "department_name"]


@admin.register(PlanTask)
class PlanTaskAdmin(PlanningReadOnlyAdmin):
    list_display = ["plan", "order", "text"]


@admin.register(CorrespondenceDepartment)
class CorrespondenceDepartmentAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "is_active"]
    list_editable = ["name", "is_active"]
    search_fields = ["code", "name"]
    list_filter = ["is_active"]


@admin.register(CorrespondenceSequence)
class CorrespondenceSequenceAdmin(admin.ModelAdmin):
    list_display = ["kind", "next_number", "updated_at"]
    readonly_fields = ["kind", "created_at", "updated_at"]
    fields = ["kind", "next_number", "created_at", "updated_at"]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        form.base_fields["next_number"].help_text = (
            "Можно указать значение меньше ранее использованного. "
            "Если номер уже занят, система автоматически выберет следующий свободный."
        )
        return form


@admin.register(CorrespondenceRecord)
class CorrespondenceRecordAdmin(admin.ModelAdmin):
    list_display = [
        "registration_number",
        "kind",
        "subject",
        "sender",
        "external_document_number",
        "department",
        "registration_date",
        "executor",
        "signed_document_status",
        "status",
    ]
    list_filter = ["kind", "status", "department", "registration_date", "is_historical_import"]
    search_fields = [
        "registration_number",
        "subject",
        "addressee",
        "addressee_person",
        "sender",
        "external_document_number",
        "legacy_executor_name",
        "related_document_number",
    ]
    readonly_fields = [
        "sequence_number",
        "registration_number",
        "is_historical_import",
        "import_source",
        "import_source_row",
        "created_by",
        "reserved_at",
        "registered_at",
        "template_generated_at",
        "created_at",
        "updated_at",
    ]

    @admin.display(description="Подписанный документ", boolean=True)
    def signed_document_status(self, obj):
        return obj.has_signed_document

    def has_add_permission(self, request):
        return False


@admin.register(ContractKind)
class ContractKindAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "is_active"]
    search_fields = ["name", "code", "description"]
    list_filter = ["is_active"]


@admin.register(DocumentPurpose)
class DocumentPurposeAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "is_active"]
    search_fields = ["name", "code", "description"]
    list_filter = ["is_active"]


class CustomFieldInline(admin.TabularInline):
    model = CustomFieldDefinition
    extra = 0


@admin.register(DocumentType)
class DocumentTypeAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "default_due_days", "is_active"]
    search_fields = ["name", "code"]
    list_filter = ["is_active"]
    inlines = [CustomFieldInline]


class ApprovalStepInline(admin.TabularInline):
    model = ApprovalStep
    extra = 0


@admin.register(ApprovalRoute)
class ApprovalRouteAdmin(admin.ModelAdmin):
    list_display = ["name", "document_type", "route_type", "is_default", "is_active"]
    list_filter = ["document_type", "route_type", "is_default", "is_active"]
    search_fields = ["name"]
    inlines = [ApprovalStepInline]


class AttachmentInline(admin.TabularInline):
    model = Attachment
    extra = 0
    can_delete = False
    show_change_link = True
    readonly_fields = ["original_name", "document_version", "size", "content_hash", "uploaded_by", "created_at", "replaced_by"]


class ApprovalTaskInline(admin.TabularInline):
    model = ApprovalTask
    extra = 0
    readonly_fields = ["completed_at"]


class DocumentApproverInline(admin.TabularInline):
    model = DocumentApprover
    extra = 0


class DocumentCommentInline(admin.TabularInline):
    model = DocumentComment
    extra = 0
    readonly_fields = ["author", "created_at"]


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ["system_number", "title", "document_type", "status", "author", "responsible", "registration_date"]
    list_filter = ["document_type", "status", "registration_date", "is_deleted"]
    search_fields = ["system_number", "internal_number", "title", "counterparty"]
    readonly_fields = ["system_number", "created_at", "updated_at", "archived_at"]
    inlines = [DocumentApproverInline, AttachmentInline, ApprovalTaskInline, DocumentCommentInline]
    fieldsets = [
        ("Регистрация", {"fields": ["document_type", "title", "system_number", "internal_number", "status"]}),
        ("Договор", {"fields": ["contract_kind", "document_purpose"]}),
        ("Ответственные", {"fields": ["author", "responsible", "department", "route", "approval_route_type", "requires_general_director_approval", "general_director"]}),
        ("Сроки и реквизиты", {"fields": ["registration_date", "due_date", "amount", "counterparty"]}),
        ("Содержание", {"fields": ["summary", "custom_data"]}),
        ("Служебное", {"fields": ["is_deleted", "archived_at", "created_at", "updated_at"]}),
    ]


    def delete_model(self, request, obj):
        self._delete_documents(request, Document.objects.filter(pk=obj.pk))

    def delete_queryset(self, request, queryset):
        self._delete_documents(request, queryset)

    def _delete_documents(self, request, queryset):
        with transaction.atomic():
            documents = list(queryset.select_for_update().order_by("pk"))
            files = list(Attachment.objects.filter(document__in=documents).exclude(file="").select_related("document"))
            for document in documents:
                log_action(request.user, document, AuditLog.DELETE,
                           f"Административное удаление документа {document.system_number}: {document.title}. Удалены вложения и история согласования.", request)
            queryset.delete()

            def remove_files():
                for attachment in files:
                    try:
                        attachment.file.storage.delete(attachment.file.name)
                    except Exception:
                        description = f"Документ {attachment.document.system_number} удалён, но файл {attachment.original_name} ({attachment.file.name}) не удалось удалить из хранилища."
                        log_action(request.user, None, AuditLog.UPDATE, description, request)
                        messages.warning(request, description)

            transaction.on_commit(remove_files)


@admin.register(Attachment)
class AttachmentAdmin(admin.ModelAdmin):
    list_display = ["original_name", "document", "document_version", "replaced_by", "hidden_at", "file_deleted_at", "management_link"]
    list_filter = ["document_version", "created_at"]
    search_fields = ["original_name", "document__system_number", "content_hash"]
    readonly_fields = ["content_hash", "size", "document_version", "created_at", "updated_at", "replaced_by", "hidden_at", "file_deleted_at"]

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    def delete_view(self, request, object_id, extra_context=None):
        if not self.has_delete_permission(request):
            raise PermissionDenied
        attachment = get_object_or_404(Attachment, pk=object_id)
        return redirect("documents:attachment_manage", pk=attachment.document_id, attachment_id=attachment.pk)

    @admin.display(description="Действия")
    def management_link(self, obj):
        return format_html('<a href="{}">Управление файлом</a>', reverse(
            "documents:attachment_manage", args=[obj.document_id, obj.pk],
        ))


@admin.register(DocumentApprover)
class DocumentApproverAdmin(admin.ModelAdmin):
    list_display = ["document", "order", "name", "approver", "due_days"]
    list_filter = ["due_days"]
    search_fields = ["document__system_number", "document__title", "approver__username", "name"]


@admin.register(ApprovalTask)
class ApprovalTaskAdmin(admin.ModelAdmin):
    list_display = [
        "document",
        "approver",
        "document_version",
        "status",
        "due_date",
        "reminder_sent_at",
        "completed_at",
        "overdue_badge",
    ]
    list_filter = ["status", "due_date"]
    search_fields = ["document__system_number", "document__title", "approver__username"]

    def overdue_badge(self, obj):
        if obj.is_overdue:
            return format_html('<span style="color:#b00020;font-weight:600;">Просрочено</span>')
        return "Нет"

    overdue_badge.short_description = "Просрочка"


@admin.register(RevisionRequest)
class RevisionRequestAdmin(admin.ModelAdmin):
    list_display = [
        "document",
        "requested_by",
        "document_version",
        "status",
        "resolved_in_version",
        "created_at",
    ]
    list_filter = ["status", "document_version", "resolved_in_version"]
    search_fields = ["document__system_number", "document__title", "requested_by__username", "comment"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(DocumentComment)
class DocumentCommentAdmin(admin.ModelAdmin):
    list_display = ["document", "author", "created_at"]
    search_fields = ["document__system_number", "text", "author__username"]


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ["created_at", "recipient", "notification_type", "title", "is_read"]
    list_filter = ["notification_type", "is_read", "created_at"]
    search_fields = ["recipient__username", "title", "message", "document__system_number"]


@admin.register(EmailDelivery)
class EmailDeliveryAdmin(admin.ModelAdmin):
    list_display = ["created_at", "recipient_email", "subject", "status", "attempts", "sent_at"]
    list_filter = ["status", "created_at", "sent_at"]
    search_fields = ["recipient_email", "subject", "message", "notification__document__system_number"]
    readonly_fields = [
        "notification",
        "recipient_email",
        "subject",
        "message",
        "link_url",
        "status",
        "attempts",
        "last_error",
        "next_attempt_at",
        "sent_at",
        "created_at",
        "updated_at",
    ]


@admin.register(PasswordResetRequest)
class PasswordResetRequestAdmin(admin.ModelAdmin):
    list_display = ["created_at", "user", "code", "status", "expires_at", "used_at"]
    list_filter = ["status", "created_at", "expires_at"]
    search_fields = ["user__username", "user__first_name", "user__last_name", "code"]
    readonly_fields = ["user", "code", "status", "expires_at", "used_at", "created_at", "updated_at"]


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ["created_at", "user", "document", "action", "ip_address"]
    list_filter = ["action", "created_at"]
    search_fields = ["message", "document__system_number", "user__username"]
    readonly_fields = ["created_at", "updated_at", "user", "document", "action", "message", "ip_address"]
