from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .call_log import cutoff
from .models import CallLogEntry, CallLogPhone, CallLogWorker
from .views import _require_parent


class CallLogFilters(forms.Form):
    period = forms.ChoiceField(
        label="Time period",
        choices=[
            ("14d", "Last 14 days"),
            ("today", "Today"),
            ("yesterday", "Yesterday"),
            ("7d", "Last 7 days"),
            ("30d", "Last 30 days"),
            ("month", "This month"),
            ("last_month", "Last month"),
            ("all", "All retained history"),
            ("custom", "Custom range"),
        ],
    )
    device = forms.ChoiceField(label="Phone", required=False)
    start = forms.DateField(
        label="From", required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    end = forms.DateField(
        label="Through", required=False,
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    direction = forms.ChoiceField(
        required=False,
        choices=[
            ("", "Both directions"),
            ("incoming", "Incoming"),
            ("outgoing", "Outgoing"),
        ],
    )
    outcome = forms.ChoiceField(
        required=False, choices=[("", "All outcomes"), *CallLogEntry.Outcome.choices]
    )

    def __init__(self, data, *, device_choices, today):
        data = data.copy()
        # Existing links with explicit dates remain custom ranges.
        period = data.get("period") or (
            "custom" if data.get("start") or data.get("end") else "14d"
        )
        data["period"] = period
        if period != "custom":
            start, end = None, today
            if period in {"7d", "14d", "30d"}:
                start = today - timedelta(days=int(period[:-1]) - 1)
            elif period == "today":
                start = today
            elif period == "yesterday":
                start = end = today - timedelta(days=1)
            elif period == "month":
                start = today.replace(day=1)
            elif period == "last_month":
                end = today.replace(day=1) - timedelta(days=1)
                start = end.replace(day=1)
            elif period == "all":
                end = None
            data["start"] = start.isoformat() if start else ""
            data["end"] = end.isoformat() if end else ""
        super().__init__(data, label_suffix="")
        self.fields["device"].choices = [("", "All phones"), *device_choices]

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["start"] > data["end"]:
            raise forms.ValidationError(
                "Choose an end date on or after the start date."
            )
        if data.get("end") == date.max:
            self.add_error("end", "Choose an end date before December 31, 9999.")
        return data


@never_cache
@login_required
@require_safe
def call_log(request):
    parent = _require_parent(request)
    zone = ZoneInfo(parent.family.timezone)
    records = CallLogEntry.objects.filter(
        family=parent.family, started_at__gte=cutoff()
    ).filter(
        Q(ended_at__isnull=False)
        | Q(started_at__lt=timezone.now() - timedelta(hours=1))
    )
    # All historical choices originate in this family's retained records.
    labels = {}
    for phone in CallLogPhone.objects.filter(entry__in=records).order_by(
        "entry__started_at", "id"
    ):
        labels[phone.device_key] = f"{phone.name} · {phone.person}"
    form = CallLogFilters(
        request.GET,
        device_choices=sorted(labels.items(), key=lambda item: item[1]),
        today=timezone.localdate(timezone=zone),
    )
    if form.is_valid():
        data = form.cleaned_data
        phone_filters = {}
        if data["device"]:
            phone_filters["phones__device_key"] = data["device"]
        if data["direction"]:
            phone_filters["phones__direction"] = data["direction"]
        if phone_filters:
            records = records.filter(**phone_filters)
        if data["outcome"]:
            records = records.filter(outcome=data["outcome"])
        if data["start"]:
            records = records.filter(
                started_at__gte=datetime.combine(data["start"], time.min, zone)
            )
        if data["end"]:
            records = records.filter(
                started_at__lt=datetime.combine(
                    data["end"] + timedelta(days=1), time.min, zone
                )
            )
    else:
        records = records.none()
    page = Paginator(records.distinct().prefetch_related("phones"), 25).get_page(
        request.GET.get("page")
    )
    for call in page:
        call.local_timestamp = call.started_at.astimezone(zone).strftime(
            "%b %d, %Y · %-I:%M %p %Z"
        )
    query = request.GET.copy()
    query["period"] = form.data["period"]
    if form.data["period"] != "custom":
        query.pop("start", None)
        query.pop("end", None)
    query.pop("page", None)
    worker = CallLogWorker.objects.filter(name=settings.CALL_LOG_SOURCE).first()
    delayed = (
        not worker
        or not worker.last_success
        or worker.last_success < timezone.now() - timedelta(minutes=1)
    )
    return render(
        request,
        "directory/call_log.html",
        {
            "section": "call_log",
            "filter_form": form,
            "page": page,
            "filter_query": query.urlencode(),
            "delayed": delayed,
            "retention_days": settings.CALL_LOG_RETENTION_DAYS,
        },
    )
