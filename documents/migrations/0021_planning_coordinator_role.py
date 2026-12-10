from django.db import migrations


def create_role(apps, schema_editor):
    alias = schema_editor.connection.alias
    content_type, _ = apps.get_model("contenttypes", "ContentType").objects.using(alias).get_or_create(
        app_label="documents", model="planningperiod",
    )
    permission, _ = apps.get_model("auth", "Permission").objects.using(alias).get_or_create(
        content_type=content_type, codename="manage_planning",
        defaults={"name": "Запуск и контроль ежемесячного планирования"},
    )
    group, _ = apps.get_model("auth", "Group").objects.using(alias).get_or_create(name="Координаторы планирования")
    group.permissions.add(permission)


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0020_userprofile_participates_in_planning_planningperiod_and_more"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]
    operations = [migrations.RunPython(create_role, migrations.RunPython.noop)]
