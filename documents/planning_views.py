from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import PlanningPeriod
from .planning import (
    extend_period, generate_order, launch_period, manages_planning, period_label,
    reports_open, save_plan, save_report, visible_plans,
)
from .planning_forms import DeadlineForm, LaunchPeriodForm, PeriodSelectionForm, ReportFormSet, TaskFormSet


def selected_period(request):
    today = timezone.localdate()
    form = PeriodSelectionForm(request.GET or {"month": today.month, "year": today.year})
    period = None
    if form.is_valid():
        period = PlanningPeriod.objects.filter(**form.cleaned_data).first()
    return form, period


def plan_url(period, tab="plan", employee_id=None):
    url = reverse("documents:planning_employee", args=[employee_id]) if employee_id else reverse("documents:planning")
    return f"{url}?month={period.month}&year={period.year}&tab={tab}"


@login_required
def planning_page(request, employee_id=None):
    selection, period = selected_period(request)
    tab = request.GET.get("tab", "plan")
    if tab not in ("plan", "report"):
        raise Http404
    plans = list(visible_plans(request.user, period)) if period else []
    target_id = employee_id or request.user.pk
    own_plan = next((plan for plan in plans if plan.employee_id == target_id), None)
    if employee_id and own_plan is None:
        raise Http404
    rows = []
    for plan in plans:
        tasks = list(plan.tasks.all())
        plan.task_count = len(tasks)
        plan.results_count = sum(bool(task.result) for task in tasks)
        if plan.employee_id != target_id:
            rows.append(plan)
    task_set = report_set = None
    errors = []
    if own_plan:
        tasks = list(own_plan.tasks.all())
        can_plan = period.accepts_plans and not any(task.result for task in tasks)
        can_report = reports_open(period) and bool(tasks)
        if request.method == "POST":
            try:
                revision = int(request.POST.get("revision", "-1"))
            except ValueError:
                revision = -1
            if tab == "plan":
                task_set = TaskFormSet(request.POST, prefix="tasks")
                if task_set.is_valid():
                    try:
                        save_plan(request.user, own_plan, [row.get("text", "") for row in task_set.cleaned_data], revision)
                        messages.success(request, "План сохранён.")
                        return redirect(plan_url(period, tab, employee_id))
                    except ValidationError as exc:
                        errors = exc.messages
            else:
                report_set = ReportFormSet(request.POST, prefix="results")
                if report_set.is_valid():
                    try:
                        results = {row["task_id"]: row.get("result", "") for row in report_set.cleaned_data}
                        if len(results) != len(report_set.forms):
                            raise ValidationError("Повторяющиеся задачи в отчёте.")
                        save_report(request.user, own_plan, results, revision)
                        messages.success(request, "Отчёт сохранён.")
                        return redirect(plan_url(period, tab, employee_id))
                    except ValidationError as exc:
                        errors = exc.messages
        if task_set is None:
            task_set = TaskFormSet(initial=[{"text": task.text} for task in tasks] or [{"text": ""}], prefix="tasks")
        if report_set is None:
            report_set = ReportFormSet(initial=[{"task_id": task.pk, "result": task.result} for task in tasks], prefix="results")
        report_items = list(zip(tasks, report_set.forms))
    else:
        can_plan = can_report = False
        report_items = []
        if request.method == "POST":
            raise PermissionDenied
    return render(request, "documents/planning/page.html", {
        "selection": selection, "period": period, "period_label": period_label(period) if period else "",
        "tab": tab, "plan": own_plan, "team": rows,
        "task_set": task_set, "report_set": report_set, "report_items": report_items,
        "can_plan": can_plan, "can_report": can_report, "errors": errors,
        "can_manage": manages_planning(request.user), "employee_view": bool(employee_id),
    })


@login_required
def planning_manage(request):
    if not manages_planning(request.user):
        raise PermissionDenied
    selection, period = selected_period(request)
    initial = selection.cleaned_data if selection.is_valid() else {}
    launch_form = LaunchPeriodForm(initial=initial)
    extension_form = DeadlineForm(initial={"deadline": period.deadline} if period else {})
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "launch":
                launch_form = LaunchPeriodForm(request.POST)
                if launch_form.is_valid():
                    period = launch_period(request.user, **launch_form.cleaned_data)
                    messages.success(request, "Сбор планов запущен. Сотрудникам отправлены внутренние уведомления.")
                    return redirect(reverse("documents:planning_manage") + f"?month={period.month}&year={period.year}")
            elif action == "extend" and period:
                extension_form = DeadlineForm(request.POST)
                if extension_form.is_valid():
                    extend_period(request.user, period, extension_form.cleaned_data["deadline"])
                    messages.success(request, "Срок продлён. Первоначальный дедлайн и отметки об опоздании сохранены.")
                    return redirect(request.get_full_path())
            else:
                messages.error(request, "Выберите период и действие.")
        except (ValidationError, IntegrityError) as exc:
            messages.error(request, " ".join(exc.messages) if isinstance(exc, ValidationError) else "Этот период уже запущен.")
    plans = list(period.plans.prefetch_related("tasks").select_related("edited_by")) if period else []
    for plan in plans:
        tasks = list(plan.tasks.all())
        plan.task_count = len(tasks)
        plan.results_count = sum(bool(task.result) for task in tasks)
    filled = sum(bool(plan.task_count) for plan in plans)
    state = request.GET.get("state", "all")
    filtered = [p for p in plans if state == "all" or (state == "filled" and p.task_count)
                or (state == "missing" and not p.task_count) or (state == "late" and p.submitted_late)]
    return render(request, "documents/planning/manage.html", {
        "selection": selection, "period": period, "period_label": period_label(period) if period else "",
        "launch_form": launch_form, "extension_form": extension_form,
        "plans": filtered, "total": len(plans), "filled": filled, "missing": len(plans) - filled,
        "can_generate": bool(plans) and filled == len(plans), "state": state,
    })


@login_required
@require_POST
def planning_order(request, pk):
    if not manages_planning(request.user):
        raise PermissionDenied
    period = get_object_or_404(PlanningPeriod, pk=pk)
    try:
        period = generate_order(request.user, period)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(reverse("documents:planning_manage") + f"?month={period.month}&year={period.year}")
    return FileResponse(period.order_file.open("rb"), as_attachment=True,
                        filename=f"Приказ о целях и задачах {period.month:02d}-{period.year}.docx")
