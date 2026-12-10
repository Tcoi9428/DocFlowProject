from django import forms
from django.contrib.auth.models import User
from django.utils import timezone

from .planning import MONTHS


class PeriodSelectionForm(forms.Form):
    month = forms.TypedChoiceField(label="Месяц", choices=MONTHS, coerce=int)
    year = forms.IntegerField(label="Год", min_value=2000, max_value=2100)


class DeadlineForm(forms.Form):
    deadline = forms.DateTimeField(
        label="Срок предоставления планов", input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
    )

    def clean_deadline(self):
        deadline = self.cleaned_data["deadline"]
        if deadline <= timezone.now():
            raise forms.ValidationError("Укажите будущую дату и время.")
        return deadline


class LaunchPeriodForm(PeriodSelectionForm, DeadlineForm):
    director = forms.ModelChoiceField(
        label="Генеральный директор для подписи приказа",
        queryset=User.objects.none(),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["director"].queryset = User.objects.filter(
            is_active=True, userprofile__is_general_director=True,
        ).select_related("userprofile")
        from .user_display import user_full_name
        self.fields["director"].label_from_instance = user_full_name


class TaskTextForm(forms.Form):
    text = forms.CharField(
        label="Задача", max_length=10000, required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


TaskFormSet = forms.formset_factory(TaskTextForm, extra=0, max_num=100, validate_max=True, absolute_max=100)


class ReportTaskForm(forms.Form):
    task_id = forms.IntegerField(widget=forms.HiddenInput)
    result = forms.CharField(label="Результат работы", required=False, max_length=10000,
                             widget=forms.Textarea(attrs={"rows": 3}))


ReportFormSet = forms.formset_factory(ReportTaskForm, extra=0, max_num=100, validate_max=True, absolute_max=100)
