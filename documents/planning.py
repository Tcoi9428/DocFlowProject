from datetime import date

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import AuditLog, EmployeePlan, Notification, PlanningPeriod, PlanTask
from .services import log_action
from .user_display import user_full_name


MONTHS = tuple(enumerate((
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
), 1))


def manages_planning(user):
    return user.is_active and (user.is_superuser or user.has_perm("documents.manage_planning"))


def visible_plans(user, period):
    plans = period.plans.select_related("employee", "department", "edited_by").prefetch_related("tasks")
    if manages_planning(user):
        return plans
    from django.db.models import Q
    return plans.filter(Q(employee=user) | Q(department__manager=user)).distinct()


def check_plan_access(user, plan):
    if not user.is_active or not visible_plans(user, plan.period).filter(pk=plan.pk).exists():
        raise PermissionDenied


def period_label(period):
    return f"{dict(MONTHS)[period.month]} {period.year} г."


def _notice(period, title, message):
    Notification.objects.bulk_create([
        Notification(
            recipient_id=employee_id, notification_type=Notification.STATUS_CHANGED,
            title=title, message=message,
            link_url=reverse("documents:planning") + f"?month={period.month}&year={period.year}",
        ) for employee_id in period.plans.values_list("employee_id", flat=True)
    ])


@transaction.atomic
def launch_period(user, year, month, deadline, director):
    if not manages_planning(user):
        raise PermissionDenied
    if not 2000 <= year <= 2100 or not 1 <= month <= 12 or deadline <= timezone.now():
        raise ValidationError("Укажите корректный период и будущий срок заполнения.")
    if not director.is_active or not director.userprofile.is_general_director:
        raise ValidationError("Выберите действующего генерального директора.")
    if PlanningPeriod.objects.filter(year=year, month=month).exists():
        raise ValidationError("Сбор планов на этот период уже запущен.")
    employees = list(User.objects.filter(
        is_active=True, userprofile__participates_in_planning=True,
        userprofile__is_general_director=False,
    ).select_related("userprofile__department"))
    if not employees:
        raise ValidationError("Не найдены сотрудники, участвующие в планировании.")
    # Snapshot the roster and labels so historical orders do not change with HR data.
    initials = "".join(part[0] + "." for part in (
        director.first_name, director.userprofile.patronymic,
    ) if part)
    signature = f"{director.last_name} {initials}".strip() if director.last_name else user_full_name(director)
    period = PlanningPeriod.objects.create(
        year=year, month=month, original_deadline=deadline, deadline=deadline,
        opened_by=user, director_signature=signature,
    )
    EmployeePlan.objects.bulk_create([
        EmployeePlan(
            period=period, employee=employee, department=employee.userprofile.department,
            department_name=str(employee.userprofile.department or "Без подразделения"),
            position=employee.userprofile.position, full_name=user_full_name(employee),
        ) for employee in employees
    ])
    _notice(period, f"Открыт сбор планов: {period_label(period)}",
            f"Заполните задачи до {timezone.localtime(deadline):%d.%m.%Y %H:%M}.")
    log_action(user, None, AuditLog.CREATE, f"Планирование {period}: запущен сбор для {len(employees)} сотрудников.")
    return period


@transaction.atomic
def extend_period(user, period, deadline):
    if not manages_planning(user):
        raise PermissionDenied
    period = PlanningPeriod.objects.select_for_update().get(pk=period.pk)
    if period.order_generated_at:
        raise ValidationError("Приказ уже сформирован. Планы зафиксированы.")
    if deadline <= max(period.deadline, timezone.now()):
        raise ValidationError("Новый срок должен быть позже текущего срока и текущего времени.")
    previous = period.deadline
    period.deadline = deadline
    period.save(update_fields=["deadline", "updated_at"])
    _notice(period, f"Продлён сбор планов: {period_label(period)}",
            f"Новый срок: {timezone.localtime(deadline):%d.%m.%Y %H:%M}. Первоначальный срок сохраняется.")
    log_action(user, None, AuditLog.UPDATE, f"Планирование {period}: срок продлён с {previous.isoformat()} до {deadline.isoformat()}.")


@transaction.atomic
def save_plan(user, plan, texts, revision):
    period = PlanningPeriod.objects.select_for_update().get(pk=plan.period_id)
    plan = EmployeePlan.objects.select_for_update().get(pk=plan.pk)
    check_plan_access(user, plan)
    if not period.accepts_plans:
        raise ValidationError("Срок заполнения истёк или приказ уже сформирован.")
    if revision != plan.revision:
        raise ValidationError("План уже изменён другим пользователем. Обновите страницу перед сохранением.")
    texts = [text.strip() for text in texts if text.strip()]
    if not texts or len(texts) > 100 or any(len(text) > 10000 for text in texts):
        raise ValidationError("Заполните от 1 до 100 задач, не более 10 000 символов в каждой.")
    if plan.tasks.exclude(result="").exists():
        raise ValidationError("По плану уже заполнен отчёт. Изменение задач недоступно.")
    plan.tasks.all().delete()
    PlanTask.objects.bulk_create([PlanTask(plan=plan, order=i, text=text) for i, text in enumerate(texts, 1)])
    now = timezone.now()
    plan.first_submitted_at = plan.first_submitted_at or now
    plan.submitted_at = now
    plan.submitted_late = plan.submitted_late or now > period.original_deadline
    plan.edited_by = user
    plan.revision += 1
    plan.save()
    log_action(user, None, AuditLog.UPDATE, f"Планирование {period}: сохранён план {plan.full_name}, задач {len(texts)}, редакция {plan.revision}.")
    return plan


def reports_open(period):
    return timezone.localdate() >= date(period.year, period.month, 1) and not period.accepts_plans


@transaction.atomic
def save_report(user, plan, results, revision):
    period = PlanningPeriod.objects.select_for_update().get(pk=plan.period_id)
    plan = EmployeePlan.objects.select_for_update().get(pk=plan.pk)
    check_plan_access(user, plan)
    if not reports_open(period):
        raise ValidationError("Отчёт доступен с начала выбранного месяца после завершения сбора планов.")
    if revision != plan.revision:
        raise ValidationError("Данные уже изменены. Обновите страницу.")
    tasks = list(plan.tasks.all())
    if not tasks or set(results) != {task.pk for task in tasks}:
        raise ValidationError("Состав задач изменился. Обновите страницу.")
    if any(len(value) > 10000 for value in results.values()):
        raise ValidationError("Результат задачи не должен превышать 10 000 символов.")
    if not any(value.strip() for value in results.values()):
        raise ValidationError("Заполните результат хотя бы одной задачи.")
    for task in tasks:
        task.result = results[task.pk].strip()
        task.save(update_fields=["result", "updated_at"])
    plan.report_updated_at = timezone.now()
    plan.revision += 1
    plan.save(update_fields=["report_updated_at", "revision", "updated_at"])
    log_action(user, None, AuditLog.UPDATE, f"Планирование {period}: сохранён отчёт {plan.full_name}.")


@transaction.atomic
def generate_order(user, period):
    if not manages_planning(user):
        raise PermissionDenied
    period = PlanningPeriod.objects.select_for_update().get(pk=period.pk)
    if period.order_file:
        return period
    plans = list(period.plans.prefetch_related("tasks"))
    if not plans or any(not list(plan.tasks.all()) for plan in plans):
        raise ValidationError("Для формирования приказа каждый участник должен заполнить хотя бы одну задачу.")
    from .planning_order import build_order
    content = build_order(period, plans)
    period.order_file.save(f"order-{period.year}-{period.month:02d}.docx", ContentFile(content), save=False)
    period.order_generated_at = timezone.now()
    period.save(update_fields=["order_file", "order_generated_at", "updated_at"])
    log_action(user, None, AuditLog.CREATE, f"Планирование {period}: сформирован приказ, планы зафиксированы.")
    return period
