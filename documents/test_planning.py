from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.dom import minidom
from zipfile import ZipFile

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Department, EmployeePlan, Notification, PlanningPeriod
from .planning import extend_period, generate_order, launch_period, save_plan, save_report, visible_plans
from .planning_order import TEMPLATE, build_order, text


class MonthlyPlanningTests(TestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.coordinator = User.objects.create_user("secretary")
        self.coordinator.groups.add(Group.objects.get(name="Координаторы планирования"))
        self.manager = User.objects.create_user("head", first_name="Иван", last_name="Петров")
        self.employee = User.objects.create_user("engineer", first_name="Павел", last_name="Иванов")
        self.outsider = User.objects.create_user("other")
        self.director = User.objects.create_user("director", first_name="Евгений", last_name="Шестаков")
        self.director.userprofile.is_general_director = True
        self.director.userprofile.patronymic = "Александрович"
        self.director.userprofile.save()
        self.technical = User.objects.create_user("technical")
        self.technical.userprofile.participates_in_planning = False
        self.technical.userprofile.save()
        self.department = Department.objects.create(code="PL", name="Инжиниринг", manager=self.manager)
        for person in (self.manager, self.employee):
            person.userprofile.department = self.department
            person.userprofile.position = "Инженер-конструктор"
            person.userprofile.save()
        self.now = timezone.now()
        self.deadline = self.now + timedelta(days=2)
        self.period = launch_period(self.coordinator, 2027, 1, self.deadline, self.director)
        self.plan = self.period.plans.get(employee=self.employee)

    def fill_all(self):
        for plan in self.period.plans.all():
            save_plan(self.coordinator, plan, ["Разработка КД", "Проверка сборки <А> & Б"], plan.revision)

    def test_launch_roster_permissions_and_notifications(self):
        self.assertEqual(self.period.plans.count(), 4)
        self.assertFalse(self.period.plans.filter(employee__in=[self.director, self.technical]).exists())
        self.assertEqual(Notification.objects.filter(link_url__contains="planning/").count(), 4)
        self.assertEqual(self.period.director_signature, "Шестаков Е.А.")
        with self.assertRaises(PermissionDenied):
            launch_period(self.employee, 2027, 2, self.deadline, self.director)
        with self.assertRaises(ValidationError):
            launch_period(self.coordinator, 2027, 1, self.deadline, self.director)

    def test_employee_and_manager_access_and_snapshot(self):
        self.assertEqual(visible_plans(self.employee, self.period).count(), 1)
        self.assertEqual(visible_plans(self.manager, self.period).count(), 2)
        with self.assertRaises(PermissionDenied):
            save_plan(self.outsider, self.plan, ["Чужой план"], 0)
        save_plan(self.manager, self.plan, ["Задача руководителя"], 0)
        self.employee.last_name = "Новое имя"
        self.employee.save()
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.full_name, "Иванов Павел")
        self.assertEqual(self.plan.edited_by, self.manager)

    def test_deadline_blocks_stale_page_and_extension_marks_late(self):
        with patch("django.utils.timezone.now", return_value=self.deadline + timedelta(seconds=1)):
            with self.assertRaises(ValidationError):
                save_plan(self.employee, self.plan, ["Просрочено"], 0)
            extend_period(self.coordinator, self.period, self.deadline + timedelta(days=2))
            save_plan(self.employee, self.plan, ["После продления"], 0)
        self.plan.refresh_from_db()
        self.period.refresh_from_db()
        self.assertTrue(self.plan.submitted_late)
        self.assertEqual(self.period.original_deadline, self.deadline)
        self.assertEqual(self.plan.tasks.count(), 1)
        with self.assertRaises(ValidationError):
            extend_period(self.coordinator, self.period, self.deadline)

    def test_on_time_unchanged_plan_stays_on_time_after_extension(self):
        save_plan(self.employee, self.plan, ["В срок"], 0)
        extend_period(self.coordinator, self.period, self.deadline + timedelta(days=3))
        self.plan.refresh_from_db()
        self.assertFalse(self.plan.submitted_late)

    def test_blank_oversized_and_concurrent_edit_are_rejected(self):
        for tasks in ([" "], ["a"] * 101, ["a" * 10001]):
            with self.assertRaises(ValidationError):
                save_plan(self.employee, self.plan, tasks, 0)
        save_plan(self.employee, self.plan, ["Первый вариант"], 0)
        with self.assertRaises(ValidationError):
            save_plan(self.manager, self.plan, ["Перезапись"], 0)
        self.assertEqual(self.plan.tasks.get().text, "Первый вариант")

    def test_order_requires_every_plan_and_freezes_on_generation(self):
        with self.assertRaises(ValidationError):
            generate_order(self.coordinator, self.period)
        self.fill_all()
        generated = generate_order(self.coordinator, self.period)
        self.assertTrue(Path(generated.order_file.path).exists())
        again = generate_order(self.coordinator, self.period)
        self.assertEqual(generated.order_file.name, again.order_file.name)
        self.plan.refresh_from_db()
        with self.assertRaises(ValidationError):
            save_plan(self.employee, self.plan, ["Изменить приказ"], self.plan.revision)
        with self.assertRaises(ValidationError):
            extend_period(self.coordinator, self.period, self.deadline + timedelta(days=3))

    def test_word_template_format_period_number_and_staff(self):
        self.fill_all()
        for year, month, expected in [(2026, 12, "декабрь 2026 г."), (2027, 1, "январь 2027 г.")]:
            self.period.year, self.period.month = year, month
            with ZipFile(BytesIO(build_order(self.period, list(self.period.plans.prefetch_related("tasks"))))) as output, ZipFile(TEMPLATE) as original:
                root = minidom.parseString(output.read("word/document.xml"))
                contents = text(root)
                self.assertIn(expected, contents)
                self.assertIn("01-04-01-", contents)
                self.assertNotIn("01-04-01-33", contents)
                self.assertNotIn("ноябрь", contents)
                self.assertNotIn("{{", contents)
                self.assertIn("Шестаков Е.А.", contents)
                self.assertIn("Иванов Павел", contents)
                self.assertIn("Проверка сборки <А> & Б", contents)
                self.assertEqual(len(root.getElementsByTagName("w:tr")), 5)
                header = text(minidom.parseString(output.read("word/header1.xml")))
                self.assertNotIn("ноября", header)
                self.assertNotIn("33", header)
                for name in original.namelist():
                    if name not in ("word/document.xml", "word/numbering.xml"):
                        self.assertEqual(output.read(name), original.read(name), name)

    def test_report_preserves_plan_and_checks_period_permissions_and_task_ids(self):
        save_plan(self.employee, self.plan, ["Задача"], 0)
        self.plan.refresh_from_db()
        task = self.plan.tasks.get()
        with self.assertRaises(ValidationError):
            save_report(self.employee, self.plan, {task.pk: "Результат"}, self.plan.revision)
        self.fill_others_and_freeze()
        with patch("django.utils.timezone.localdate", return_value=timezone.datetime(2027, 1, 15).date()):
            with self.assertRaises(PermissionDenied):
                save_report(self.outsider, self.plan, {task.pk: "Результат"}, self.plan.revision)
            with self.assertRaises(ValidationError):
                save_report(self.employee, self.plan, {task.pk + 1000: "Результат"}, self.plan.revision)
            save_report(self.manager, self.plan, {task.pk: "Работа выполнена"}, self.plan.revision)
        task.refresh_from_db()
        self.assertEqual(task.text, "Задача")
        self.assertEqual(task.result, "Работа выполнена")

    def fill_others_and_freeze(self):
        for plan in self.period.plans.exclude(pk=self.plan.pk):
            save_plan(self.coordinator, plan, ["Задача"], plan.revision)
        generate_order(self.coordinator, self.period)

    def test_http_plan_manager_dashboard_and_authorization(self):
        self.client.force_login(self.employee)
        url = reverse("documents:planning") + "?month=1&year=2027"
        response = self.client.get(url)
        self.assertContains(response, 'name="tasks-0-text"')
        self.assertContains(response, "Мой план")
        self.assertNotContains(response, self.outsider.username)
        self.assertEqual(self.client.get(reverse("documents:planning_manage")).status_code, 403)
        other = reverse("documents:planning_employee", args=[self.outsider.pk]) + "?month=1&year=2027"
        self.assertEqual(self.client.get(other).status_code, 404)
        data = {"revision": 0, "tasks-TOTAL_FORMS": 2, "tasks-INITIAL_FORMS": 0,
                "tasks-0-text": "Задача 1", "tasks-1-text": "Задача 2"}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.plan.tasks.count(), 2)
        self.client.force_login(self.coordinator)
        dashboard = self.client.get(reverse("documents:planning_manage") + "?month=1&year=2027")
        self.assertEqual(dashboard.context["filled"], 1)
        self.assertEqual(dashboard.context["missing"], 3)
        self.assertFalse(dashboard.context["can_generate"])

    def test_bad_period_and_missing_formset_and_export_permissions(self):
        self.client.force_login(self.employee)
        self.assertEqual(self.client.get(reverse("documents:planning") + "?month=99&year=x").status_code, 200)
        response = self.client.post(reverse("documents:planning") + "?month=1&year=2027", {"revision": 0})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.plan.tasks.exists())
        self.assertEqual(self.client.post(reverse("documents:planning_order", args=[self.period.pk])).status_code, 403)

    def test_coordinator_can_launch_period_from_browser_form(self):
        self.client.force_login(self.coordinator)
        url = reverse("documents:planning_manage") + "?month=2&year=2027"
        response = self.client.post(url, {"action": "launch", "month": 2, "year": 2027,
                                         "deadline": timezone.localtime(self.deadline).strftime("%Y-%m-%dT%H:%M"),
                                         "director": self.director.pk})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(PlanningPeriod.objects.filter(month=2, year=2027).exists())
