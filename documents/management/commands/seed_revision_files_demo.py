from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from documents.models import ApprovalRoute, ApprovalTask, Document, DocumentApprover, DocumentType
from documents.services import create_document_attachment, return_for_revision, start_approval


class Command(BaseCommand):
    help = "Создает локальный тест замены договора и приложений в ответе на замечание."

    def add_arguments(self, parser):
        parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Адрес локального приложения.")
        parser.add_argument("--new", action="store_true", help="Создать ещё один тестовый документ без изменения предыдущего.")
        parser.add_argument("--sequential", action="store_true", help="Использовать последовательный маршрут.")

    def handle(self, *args, **options):
        if not settings.DEBUG or settings.DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3":
            raise CommandError("Команда разрешена только локально: DEBUG=True и SQLite.")
        try:
            author = User.objects.get(username="user")
            manager = User.objects.get(username="manager")
            director = User.objects.get(username="director")
            kind = DocumentType.objects.get(code="DOG")
        except (User.DoesNotExist, DocumentType.DoesNotExist):
            raise CommandError("Сначала подготовьте локальные демоданные командой seed_demo.")
        route_type = ApprovalRoute.SEQUENTIAL if options["sequential"] else ApprovalRoute.PARALLEL
        marker = f"DEMO-REVISION-FILES-{route_type}"
        document = Document.objects.filter(internal_number=marker, is_deleted=False).first()
        if not document or options["new"]:
            with transaction.atomic():
                document = Document.objects.create(
                    title="ТЕСТ: исправление договора и нескольких приложений",
                    internal_number=marker, document_type=kind, author=author, responsible=author,
                    approval_route_type=route_type,
                    summary="Тестовый документ без рабочих данных. Замените основной договор и приложение 1; приложение 2 оставьте без изменений.",
                )
                DocumentApprover.objects.create(document=document, approver=manager, order=1)
                DocumentApprover.objects.create(document=document, approver=director, order=2)
                originals = {
                    "Договор.txt": "ТЕСТОВЫЙ ДОГОВОР\nВерсия 1. Срок оплаты: 10 дней. Срок работ: 30 дней.\n",
                    "Приложение 1 — Спецификация.txt": "ТЕСТОВАЯ СПЕЦИФИКАЦИЯ\nВерсия 1. Комплект поставки: насос, двигатель.\n",
                    "Приложение 2 — Справочная информация.txt": "СПРАВОЧНАЯ ИНФОРМАЦИЯ\nКонтекст согласования. Этот файл заменять не требуется.\n",
                }
                for name, content in originals.items():
                    create_document_attachment(document, author, ContentFile(content.encode("utf-8"), name=name))
                start_approval(document, author)
                task = document.approval_tasks.get(approver=manager, status=ApprovalTask.PENDING)
                return_for_revision(task, manager, comment="В договоре укажите срок оплаты 15 дней, в приложении 1 добавьте запасные части. Приложение 2 оставьте без изменений.")
        fixtures = Path(settings.BASE_DIR) / "outputs" / "revision-demo"
        fixtures.mkdir(parents=True, exist_ok=True)
        for version in (2, 3):
            (fixtures / f"Договор_v{version}.txt").write_text(
                f"ТЕСТОВЫЙ ДОГОВОР\nИсправленная редакция {version}. Срок оплаты: 15 дней. Срок работ: 30 дней.\n", encoding="utf-8",
            )
            (fixtures / f"Спецификация_v{version}.txt").write_text(
                f"ТЕСТОВАЯ СПЕЦИФИКАЦИЯ\nИсправленная редакция {version}. Комплект поставки: насос, двигатель, запасные части.\n", encoding="utf-8",
            )
        self.stdout.write(self.style.SUCCESS(f"Тестовый документ: {options['base_url'].rstrip('/')}/documents/{document.pk}/"))
        self.stdout.write(f"ID: {document.pk}; номер: {document.system_number}; ответственный: user; согласующий: manager")
        self.stdout.write(f"Исправленные файлы для выбора: {fixtures}")
        self.stdout.write("Вход: user/user или admin/admin. Документ уже возвращен на доработку.")
