"""
clock_in_out.py

This module is used register endpoints to the check-in check-out functionalities
"""

import ipaddress
import json
import logging
import math
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request as URLRequest,
    build_opener,
)

logger = logging.getLogger(__name__)
from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required as django_login_required
from django.contrib import messages
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.http import HttpResponseForbidden, JsonResponse
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from PIL import Image, UnidentifiedImageError

from attendance.methods.utils import (
    activity_datetime,
    employee_exists,
    format_time,
    overtime_calculation,
    shift_schedule_today,
    strtime_seconds,
)
from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceGeneralSetting,
    AttendanceLateComeEarlyOut,
    AttendanceLocationSample,
    GraceTime,
)
from attendance.views.views import attendance_validate
from base.context_processors import (
    enable_late_come_early_out_tracking,
    timerunner_enabled,
)
from base.models import AttendanceAllowedIP, Company, EmployeeShiftDay
from horilla.decorators import hx_request_required, login_required
from horilla.horilla_middlewares import _thread_locals
from horilla.http import HorillaRedirect

MAX_ATTENDANCE_PHOTO_SIZE = 5 * 1024 * 1024
MAX_LOCATION_ACCURACY_METERS = Decimal("1000")


class _RejectGeocoderRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _parse_attendance_location(data):
    try:
        latitude = Decimal(str(data.get("latitude", "")))
        longitude = Decimal(str(data.get("longitude", "")))
        accuracy = Decimal(str(data.get("accuracy", "")))
    except (InvalidOperation, TypeError, ValueError):
        return None, _("A valid location is required.")

    if (
        not latitude.is_finite()
        or not longitude.is_finite()
        or not accuracy.is_finite()
        or not Decimal("-90") <= latitude <= Decimal("90")
        or not Decimal("-180") <= longitude <= Decimal("180")
        or accuracy < 0
        or accuracy > MAX_LOCATION_ACCURACY_METERS
    ):
        return None, _("The location is invalid or too imprecise. Please try again.")
    return {
        "latitude": latitude,
        "longitude": longitude,
        "accuracy": accuracy,
    }, None


def _reverse_geocode_location(location):
    reverse_url = getattr(settings, "ATTENDANCE_REVERSE_GEOCODER_URL", "")
    if not reverse_url:
        return None, _("The local location-name service is not configured.")

    try:
        parsed_url = urlsplit(reverse_url)
    except ValueError:
        return None, _("The local location-name service is configured incorrectly.")
    if parsed_url.scheme not in {"http", "https"} or parsed_url.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
        "nominatim",
    }:
        logger.error("Attendance geocoder URL must point to a local Nominatim service.")
        return None, _("The local location-name service is configured incorrectly.")

    query = urlencode(
        {
            "format": "jsonv2",
            "lat": str(location["latitude"]),
            "lon": str(location["longitude"]),
            "zoom": "18",
            "addressdetails": "1",
        }
    )
    request = URLRequest(
        f"{reverse_url}?{query}",
        headers={"Accept": "application/json", "User-Agent": "EMPLY attendance"},
    )
    try:
        opener = build_opener(_RejectGeocoderRedirects)
        with opener.open(request, timeout=8) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        logger.warning(
            "Local attendance reverse geocoder returned HTTP %s.",
            error.code,
        )
        return None, _("Could not find a place name for this location. Please try again.")
    except (
        URLError,
        TimeoutError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as error:
        logger.warning(
            "Local attendance reverse geocoder request failed (%s): %s",
            type(error).__name__,
            error,
        )
        return None, _("Could not find a place name for this location. Please try again.")

    if not isinstance(result, dict):
        return None, _("Could not find a place name for this location. Please try again.")
    if result.get("type") == "country" and result.get(
        "category", result.get("class")
    ) == "place":
        return None, _("No mapped place name was found here. Please retry from a nearby open location.")
    location_name = result.get("display_name")
    if not isinstance(location_name, str) or not location_name.strip():
        return None, _("No mapped place name was found here. Please retry from a nearby open location.")
    return location_name.strip()[:500], None


def _attendance_capture_proof(request):
    photo = request.FILES.get("attendance_photo")
    if photo is None:
        return None, _("A photo is required to record attendance.")
    if photo.size <= 0 or photo.size > MAX_ATTENDANCE_PHOTO_SIZE:
        return None, _("The photo must be smaller than 5 MB.")
    try:
        image = Image.open(photo)
        if image.format not in {"JPEG", "PNG", "WEBP"}:
            return None, _("Please upload a JPEG, PNG, or WebP photo.")
        if image.width > 6000 or image.height > 6000:
            return None, _("The photo dimensions are too large.")
        image.verify()
        photo.seek(0)
    except (
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        ValueError,
    ):
        return None, _("The uploaded file is not a valid image.")

    location, error = _parse_attendance_location(request.POST)
    if error:
        return None, error
    try:
        location_proof = signing.loads(
            request.POST.get("location_proof", ""),
            salt="attendance.location-name",
            max_age=300,
        )
    except (BadSignature, SignatureExpired):
        return None, _("Please capture and verify your location again.")

    employee = getattr(request.user, "employee_get", None)
    if (
        not isinstance(location_proof, dict)
        or employee is None
        or location_proof.get("employee_id") != employee.pk
        or location_proof.get("latitude") != str(location["latitude"])
        or location_proof.get("longitude") != str(location["longitude"])
        or location_proof.get("accuracy") != str(location["accuracy"])
        or not isinstance(location_proof.get("location_name"), str)
    ):
        return None, _("Please capture and verify your location again.")
    return {
        "photo": photo,
        **location,
        "location_name": location_proof["location_name"].strip()[:500],
    }, None


def _distance_between_coordinates(latitude_a, longitude_a, latitude_b, longitude_b):
    earth_radius_meters = 6_371_000
    lat_a, lat_b = math.radians(float(latitude_a)), math.radians(float(latitude_b))
    delta_lat = lat_b - lat_a
    delta_lon = math.radians(float(longitude_b) - float(longitude_a))
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
    )
    return earth_radius_meters * 2 * math.asin(min(1, math.sqrt(haversine)))


def _local_attendance_datetime(value):
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    return timezone.localtime(value)


def _save_location_sample(activity, location, *, force=False):
    latest = activity.location_samples.order_by("-recorded_at", "-id").first()
    now = timezone.now()
    if latest and not force:
        elapsed = (now - latest.recorded_at).total_seconds()
        distance = _distance_between_coordinates(
            latest.latitude,
            latest.longitude,
            location["latitude"],
            location["longitude"],
        )
        if elapsed < 30 and distance < 100:
            return False
    AttendanceLocationSample.objects.create(
        attendance_activity=activity,
        latitude=location["latitude"],
        longitude=location["longitude"],
        accuracy=location["accuracy"],
        recorded_at=now,
    )
    return True


def _portal_attendance_button(action, activity_id=None, *, include_timer=False):
    is_check_out = action == "check-out"
    label = _("Check-Out") if is_check_out else _("Check-In")
    button_class = (
        "oh-btn oh-btn--warning-outline mr-2 employee-attendance-action "
        "employee-attendance-action--clocked-in"
        if is_check_out
        else "oh-btn oh-btn--success-outline mr-2 employee-attendance-action"
    )
    icon = "exit-outline" if is_check_out else "time-outline"
    attributes = format_html(
        'data-attendance-capture="{}" data-attendance-url="{}" '
        'data-location-sample-url="{}" data-activity-id="{}"',
        action,
        reverse("clock-out" if is_check_out else "clock-in"),
        (
            reverse("attendance-location-sample", args=[activity_id])
            if activity_id
            else ""
        ),
        activity_id or "",
    )
    timer = (
        format_html(
            '<span class="time-runner" role="timer" aria-label="{}"></span>',
            _("Time since check-in"),
        )
        if include_timer
        else ""
    )
    return format_html(
        '<button class="{}" {} aria-label="{}">'
        '<ion-icon class="oh-navbar__clock-icon" name="{}" aria-hidden="true"></ion-icon>'
        '<span class="hr-Check-In-out-text">{}</span>{}</button>',
        button_class,
        attributes,
        label,
        icon,
        label,
        timer,
    )


def attendance_location_sample(request, activity_id):
    """Save a throttled route point for the authenticated employee's open portal session."""
    employee = getattr(request.user, "employee_get", None)
    if employee is None or employee.attendance_source != "emply_portal":
        return HttpResponseForbidden(_("Location tracking is unavailable."))
    activity = get_object_or_404(
        AttendanceActivity.objects.select_related("employee_id"),
        pk=activity_id,
        employee_id=employee,
        clock_out__isnull=True,
    )
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": _("Invalid location data.")}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": _("Invalid location data.")}, status=400)
    location, error = _parse_attendance_location(payload)
    if error:
        return JsonResponse({"error": str(error)}, status=400)
    stored = _save_location_sample(activity, location)
    return JsonResponse({"stored": stored})


attendance_location_sample = django_login_required(
    require_POST(attendance_location_sample)
)


def attendance_location_name(request):
    """Resolve coordinates using the configured self-hosted Nominatim service."""
    employee = getattr(request.user, "employee_get", None)
    if employee is None or employee.attendance_source != "emply_portal":
        return HttpResponseForbidden(_("Location lookup is unavailable."))
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": _("Invalid location data.")}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"error": _("Invalid location data.")}, status=400)
    location, error = _parse_attendance_location(payload)
    if error:
        return JsonResponse({"error": str(error)}, status=400)
    location_name, error = _reverse_geocode_location(location)
    if error:
        logger.warning(
            "Attendance coordinates accepted without a mapped place name: %s",
            error,
        )
        location_name = ""
    location_proof = signing.dumps(
        {
            "employee_id": employee.pk,
            "latitude": str(location["latitude"]),
            "longitude": str(location["longitude"]),
            "accuracy": str(location["accuracy"]),
            "location_name": location_name,
        },
        salt="attendance.location-name",
    )
    return JsonResponse(
        {
            "location_name": location_name or "",
            "location_proof": location_proof,
        }
    )


attendance_location_name = django_login_required(
    require_POST(attendance_location_name)
)


def clock_in_attendance_and_activity(
    employee,
    date_today,
    attendance_date,
    day,
    now,
    shift,
    minimum_hour,
    start_time,
    end_time,
    in_datetime,
    attendance_source,
):
    """
    This method is used to create attendance activity or attendance when an employee clocks-in
    args:
        employee        : employee instance
        date_today      : date
        attendance_date : the date that attendance for
        day             : shift day
        now             : current time
        shift           : shift object
        minimum_hour    : minimum hour in shift schedule
        start_time      : start time in shift schedule
        end_time        : end time in shift schedule
    """

    in_datetime = _local_attendance_datetime(in_datetime)
    clock_in_time = in_datetime.time()

    # attendance activity create
    activity = AttendanceActivity.objects.filter(
        employee_id=employee,
        attendance_date=attendance_date,
        clock_in_date=date_today,
        shift_day=day,
        clock_out=None,
    ).first()

    if activity and not activity.clock_out:
        activity.clock_out = clock_in_time
        activity.clock_out_date = date_today
        activity.out_datetime = in_datetime
        activity.save()

    new_activity = AttendanceActivity.objects.create(
        employee_id=employee,
        attendance_date=attendance_date,
        clock_in_date=date_today,
        shift_day=day,
        clock_in=clock_in_time,
        in_datetime=in_datetime,
    )
    # create attendance if not exist
    attendance, created = Attendance.objects.get_or_create(
        employee_id=employee, attendance_date=attendance_date,
        defaults={
            'shift_id': shift,
            'work_type_id': employee.employee_work_info.work_type_id,
            'attendance_day': day,
            'attendance_clock_in': clock_in_time,
            'attendance_clock_in_date': date_today,
            'minimum_hour': minimum_hour,
            'attendance_source': attendance_source,
        }
    )

    if not created:
        attendance.attendance_clock_out = None
        attendance.attendance_clock_out_date = None
        attendance.attendance_source = attendance.attendance_source or attendance_source
        attendance.save()
        # delete if the attendance marked the early out
        early_out_instance = attendance.late_come_early_out.filter(type="early_out")
        if early_out_instance.exists():
            early_out_instance[0].delete()
    return attendance


@login_required
@hx_request_required
def clock_in(request):
    """
    This method is used to mark the attendance once per a day and multiple attendance activities.
    """
    is_biometric_request = bool(request.__dict__.get("datetime"))

    # check wether check in/check out feature is enabled
    selected_company = request.session.get("selected_company")
    if selected_company == "all":
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=None
        ).first()
    else:
        company = Company.objects.filter(id=selected_company).first()
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=company
        ).first()
    # request.__dict__.get("datetime")' used to check if the request is from a biometric device
    if (
        attendance_general_settings
        and attendance_general_settings.enable_check_in
        or request.__dict__.get("datetime")
    ):
        allowed_attendance_ips = AttendanceAllowedIP.objects.first()

        if (
            not request.__dict__.get("datetime")
            and allowed_attendance_ips
            and allowed_attendance_ips.is_enabled
        ):

            x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
            ip = request.META.get("REMOTE_ADDR")
            if x_forwarded_for:
                ip = x_forwarded_for.split(",")[0]

            allowed_ips = allowed_attendance_ips.additional_data.get("allowed_ips", [])
            ip_allowed = False
            for allowed_ip in allowed_ips:
                try:
                    if ipaddress.ip_address(ip) in ipaddress.ip_network(
                        allowed_ip, strict=False
                    ):
                        ip_allowed = True
                        break
                except ValueError:
                    continue

            if not ip_allowed:
                return HttpResponse(_("You cannot mark attendance from this network"))

        employee, work_info = employee_exists(request)
        datetime_now = timezone.now()
        if request.__dict__.get("datetime"):
            datetime_now = request.datetime
        datetime_now = _local_attendance_datetime(datetime_now)
        if employee and work_info is not None:
            requires_capture = (
                not is_biometric_request
                and employee.attendance_source == "emply_portal"
            )
            if requires_capture and request.method != "POST":
                return HttpResponse(
                    _("Please capture a photo and location to check in."), status=405
                )
            if (
                is_biometric_request
                and employee.attendance_source != "biometric_machine"
            ):
                messages.error(
                    request,
                    _(
                        "This attendance source is not enabled for this employee."
                    ),
                )
                return HorillaRedirect(request)
            capture_proof = None
            if requires_capture:
                capture_proof, error = _attendance_capture_proof(request)
                if error:
                    return HttpResponse(str(error), status=400)
            shift = work_info.shift_id
            date_today = datetime_now.date()
            if request.__dict__.get("date"):
                date_today = request.date
            attendance_date = date_today
            day = date_today.strftime("%A").lower()
            day = EmployeeShiftDay.objects.get(day=day)
            now = datetime_now.strftime("%H:%M")
            if request.__dict__.get("time"):
                now = request.time.strftime("%H:%M")
            now_sec = strtime_seconds(now)
            mid_day_sec = strtime_seconds("12:00")
            minimum_hour, start_time_sec, end_time_sec = shift_schedule_today(
                day=day, shift=shift
            )
            if start_time_sec > end_time_sec:
                # night shift
                # ------------------
                # Night shift in Horilla consider a 24 hours from noon to next day noon,
                # the shift day taken today if the attendance clocked in after 12 O clock.

                if mid_day_sec > now_sec:
                    # Here you need to create attendance for yesterday

                    date_yesterday = date_today - timedelta(days=1)
                    day_yesterday = date_yesterday.strftime("%A").lower()
                    day_yesterday = EmployeeShiftDay.objects.get(day=day_yesterday)
                    minimum_hour, start_time_sec, end_time_sec = shift_schedule_today(
                        day=day_yesterday, shift=shift
                    )
                    attendance_date = date_yesterday
                    day = day_yesterday
            attendance_source = (
                "Biometric Machine"
                if request.__dict__.get("datetime")
                else "EMPLY Portal"
            )
            attendance = clock_in_attendance_and_activity(
                employee=employee,
                date_today=date_today,
                attendance_date=attendance_date,
                day=day,
                now=now,
                shift=shift,
                minimum_hour=minimum_hour,
                start_time=start_time_sec,
                end_time=end_time_sec,
                in_datetime=datetime_now,
                attendance_source=attendance_source,
            )
            attendance_activity = employee.get_open_attendance_activity()
            if capture_proof and attendance_activity:
                attendance_activity.check_in_photo = capture_proof["photo"]
                attendance_activity.check_in_latitude = capture_proof["latitude"]
                attendance_activity.check_in_longitude = capture_proof["longitude"]
                attendance_activity.check_in_accuracy = capture_proof["accuracy"]
                attendance_activity.check_in_location_name = capture_proof[
                    "location_name"
                ]
                attendance_activity.save(
                    update_fields=[
                        "check_in_photo",
                        "check_in_latitude",
                        "check_in_longitude",
                        "check_in_accuracy",
                        "check_in_location_name",
                    ]
                )
                _save_location_sample(attendance_activity, capture_proof, force=True)
            script = ""
            time_runner_enabled = timerunner_enabled(request)["enabled_timerunner"]
            if time_runner_enabled:
                script = """
                <script>
                    $(".time-runner").removeClass("stop-runner");
                    run = 1;
                    at_work_seconds = {at_work_seconds_forecasted};
                    $(".employee-attendance-action .time-runner").text(secondsToDuration(at_work_seconds));
                </script>
                """.format(
                    at_work_seconds_forecasted=employee.get_current_attendance_session_seconds()
                )

            if (
                not is_biometric_request
                and employee.attendance_source == "emply_portal"
                and attendance_activity
            ):
                button = _portal_attendance_button(
                    "check-out",
                    attendance_activity.pk,
                    include_timer=time_runner_enabled,
                )
            else:
                button = format_html(
                    '<button class="oh-btn oh-btn--warning-outline mr-2 '
                    'employee-attendance-action employee-attendance-action--clocked-in" '
                    'hx-get="/attendance/clock-out" hx-target="#attendance-activity-container" '
                    'hx-swap="innerHTML" aria-label="{}">'
                    '<ion-icon class="oh-navbar__clock-icon" name="exit-outline" '
                    'aria-hidden="true"></ion-icon><span class="hr-Check-In-out-text">{}</span>'
                    '{}</button>',
                    _("Check-Out"),
                    _("Check-Out"),
                    (
                        format_html(
                            '<span class="time-runner" role="timer" aria-label="{}"></span>',
                            _("Time since check-in"),
                        )
                        if time_runner_enabled
                        else ""
                    ),
                )
            return HttpResponse(str(button) + script)
        return HttpResponse(
            _(
                "You Don't have work information filled or your employee detail neither entered "
            )
        )
    else:
        messages.error(request, _("Check in/Check out feature is not enabled."))
        return HorillaRedirect(request)


def clock_out_attendance_and_activity(employee, date_today, now, out_datetime=None):
    """
    Clock out the attendance and activity
    args:
        employee    : employee instance
        date_today  : today date
        now         : now
    """

    if out_datetime is not None:
        out_datetime = _local_attendance_datetime(out_datetime)
        date_today = out_datetime.date()
        now = out_datetime.strftime("%H:%M")
        clock_out_time = out_datetime.time()
    else:
        clock_out_time = datetime.strptime(now, "%H:%M").time()

    attendance_activities = AttendanceActivity.objects.filter(
        employee_id=employee,
    ).order_by("attendance_date", "id")
    attendance_activity = None  # Initialize attendance_activity

    if attendance_activities.filter(clock_out__isnull=True).exists():
        attendance_activity = attendance_activities.filter(
            clock_out__isnull=True
        ).last()
        attendance_activity.clock_out = clock_out_time
        attendance_activity.clock_out_date = date_today
        attendance_activity.out_datetime = out_datetime
        attendance_activity.save()

        attendance_activities = attendance_activities.filter(
            attendance_date=attendance_activity.attendance_date
        )
        # Here calculate the total durations between the attendance activities

        duration = 0
        for activity in attendance_activities:
            in_datetime, out_datetime = activity_datetime(activity)
            difference = out_datetime - in_datetime
            days_second = difference.days * 24 * 3600
            seconds = difference.seconds
            total_seconds = days_second + seconds
            duration = duration + total_seconds
        duration = format_time(duration)
        # update clock out of attendance
        attendance = Attendance.objects.filter(employee_id=employee).order_by(
            "-attendance_date", "-id"
        )[0]
        attendance.attendance_clock_out = now + ":00"
        attendance.attendance_clock_out_date = date_today
        attendance.attendance_worked_hour = duration
        # Overtime calculation
        attendance.attendance_overtime = overtime_calculation(attendance)

        # Auto-validate attendance and skip the manual validation step
        attendance.attendance_validated = True
        attendance.save()

        return attendance

    logger.error("No attendance clock in activity found that needs clocking out.")
    return


def late_come_create_obj(attendance):
    """
    Used to create late come report
    args:
        attendance : attendance obj
    """
    if AttendanceLateComeEarlyOut.objects.filter(
        type="late_come", attendance_id=attendance
    ).exists():
        late_come_obj = AttendanceLateComeEarlyOut.objects.filter(
            type="late_come", attendance_id=attendance
        ).first()
    else:
        late_come_obj = AttendanceLateComeEarlyOut()
    late_come_obj.type = "late_come"
    late_come_obj.attendance_id = attendance
    late_come_obj.employee_id = attendance.employee_id
    late_come_obj.save()
    return late_come_obj


def late_come(attendance, start_time, end_time, shift):
    """
    This method is used to mark late coming attendance
    """
    if not enable_late_come_early_out_tracking(None).get("tracking"):
        return

    # attendance.attendance_clock_in is already a datetime.time object
    clock_in_time = attendance.attendance_clock_in

    now_sec = strtime_seconds(clock_in_time.strftime("%H:%M"))

    grace_time_config = None
    if shift and shift.grace_time_id and shift.grace_time_id.is_active and shift.grace_time_id.allowed_clock_in:
        grace_time_config = shift.grace_time_id
    else:
        grace_time_config = GraceTime.objects.filter(is_default=True, is_active=True, allowed_clock_in=True).first()

    normal_grace_end_sec = start_time
    grace_late_end_sec = start_time

    if grace_time_config:
        normal_grace_end_sec += grace_time_config.allowed_time_in_secs
        if hasattr(grace_time_config, 'grace_late_window_minutes'):
            grace_late_end_sec = normal_grace_end_sec + (grace_time_config.grace_late_window_minutes * 60)
        else:
            grace_late_end_sec = normal_grace_end_sec

    # If the clock-in time is beyond the grace_late_end_sec (or normal_grace_end_sec if no grace_late_window), it's considered late.
    if now_sec > grace_late_end_sec:
        late_come_create_obj(attendance)
    return


def early_out_create(attendance):
    """
    Used to create early out report
    args:
        attendance : attendance obj
    """
    if AttendanceLateComeEarlyOut.objects.filter(
        type="early_out", attendance_id=attendance
    ).exists():
        late_come_obj = AttendanceLateComeEarlyOut.objects.filter(
            type="early_out", attendance_id=attendance
        ).first()
    else:
        late_come_obj = AttendanceLateComeEarlyOut()
    late_come_obj.type = "early_out"
    late_come_obj.attendance_id = attendance
    late_come_obj.employee_id = attendance.employee_id
    late_come_obj.save()
    return late_come_obj


def early_out(attendance, start_time, end_time, shift):
    """
    This method is used to mark the early check-out attendance before the shift ends
    args:
        attendance : attendance obj
        start_time : attendance day shift start time
        start_end : attendance day shift end time
    """
    if not enable_late_come_early_out_tracking(None).get("tracking"):
        return

    clock_out_time = attendance.attendance_clock_out
    if isinstance(clock_out_time, str):
        clock_out_time = datetime.strptime(clock_out_time, "%H:%M:%S")

    now_sec = strtime_seconds(clock_out_time.strftime("%H:%M"))
    mid_day_sec = strtime_seconds("12:00")
    # Checking gracetime allowance before creating early out
    if shift and shift.grace_time_id:
        if (
            shift.grace_time_id.is_active == True
            and shift.grace_time_id.allowed_clock_out == True
        ):
            now_sec += shift.grace_time_id.allowed_time_in_secs
    elif GraceTime.objects.filter(is_default=True, is_active=True).exists():
        grace_time = GraceTime.objects.filter(
            is_default=True,
            is_active=True,
        ).first()
        # Setting allowance for the check out time if grace allocate for clock out event
        if grace_time.allowed_clock_out:
            now_sec += grace_time.allowed_time_in_secs
    else:
        pass
    if start_time > end_time:
        # Early out condition for night shift
        if now_sec < mid_day_sec:
            if now_sec < end_time:
                # Early out condition for general shift
                early_out_create(attendance)
        else:
            early_out_create(attendance)
        return
    if end_time > now_sec:
        early_out_create(attendance)
    return


@login_required
@hx_request_required
def clock_out(request):
    """
    This method is used to set the out date and time for attendance and attendance activity
    """
    is_biometric_request = bool(request.__dict__.get("datetime"))

    # check wether check in/check out feature is enabled
    selected_company = request.session.get("selected_company")
    if selected_company == "all":
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=None
        ).first()
    else:
        company = Company.objects.filter(id=selected_company).first()
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=company
        ).first()
    if (
        attendance_general_settings
        and attendance_general_settings.enable_check_in
        or request.__dict__.get("datetime")
    ):
        datetime_now = timezone.now()
        if request.__dict__.get("datetime"):
            datetime_now = request.datetime
        datetime_now = _local_attendance_datetime(datetime_now)
        employee, work_info = employee_exists(request)
        shift = work_info.shift_id
        date_today = datetime_now.date()
        if request.__dict__.get("date"):
            date_today = request.date
        day = date_today.strftime("%A").lower()
        day = EmployeeShiftDay.objects.get(day=day)
        attendance = (
            Attendance.objects.filter(employee_id=employee)
            .order_by("id", "attendance_date")
            .last()
        )
        if attendance is not None:
            if not attendance.attendance_day:
                day_name = attendance.attendance_date.strftime("%A").lower()
                attendance.attendance_day = EmployeeShiftDay.objects.get(day=day_name)
                attendance.save(update_fields=["attendance_day"])
            day = attendance.attendance_day
        requires_capture = (
            not is_biometric_request
            and employee.attendance_source == "emply_portal"
        )
        if requires_capture and request.method != "POST":
            return HttpResponse(
                _("Please capture a photo and location to check out."), status=405
            )
        if (
            is_biometric_request
            and employee.attendance_source != "biometric_machine"
        ):
            messages.error(
                request,
                _(
                    "This attendance source is not enabled for this employee."
                ),
            )
            return HorillaRedirect(request)
        capture_proof = None
        active_activity = None
        if requires_capture:
            capture_proof, error = _attendance_capture_proof(request)
            if error:
                return HttpResponse(str(error), status=400)
            active_activity = (
                AttendanceActivity.objects.filter(
                    employee_id=employee,
                    clock_out__isnull=True,
                )
                .order_by("attendance_date", "id")
                .last()
            )
            if active_activity is None:
                return HttpResponse(
                    _("No active check-in was found. Refresh the page and try again."),
                    status=409,
                )
        now = datetime_now.strftime("%H:%M")
        if request.__dict__.get("time"):
            now = request.time.strftime("%H:%M")
        minimum_hour, start_time_sec, end_time_sec = shift_schedule_today(
            day=day, shift=shift
        )
        attendance = clock_out_attendance_and_activity(
            employee=employee, date_today=date_today, now=now, out_datetime=datetime_now
        )
        if attendance and capture_proof and active_activity:
            active_activity.check_out_photo = capture_proof["photo"]
            active_activity.check_out_latitude = capture_proof["latitude"]
            active_activity.check_out_longitude = capture_proof["longitude"]
            active_activity.check_out_accuracy = capture_proof["accuracy"]
            active_activity.check_out_location_name = capture_proof[
                "location_name"
            ]
            active_activity.save(
                update_fields=[
                    "check_out_photo",
                    "check_out_latitude",
                    "check_out_longitude",
                    "check_out_accuracy",
                    "check_out_location_name",
                ]
            )
            _save_location_sample(active_activity, capture_proof, force=True)
        if attendance:
            early_out_instance = attendance.late_come_early_out.filter(type="early_out")
            is_night_shift = attendance.is_night_shift()
            next_date = attendance.attendance_date + timedelta(days=1)
            if not early_out_instance.exists():
                if is_night_shift:
                    now_sec = strtime_seconds(now)
                    mid_sec = strtime_seconds("12:00")

                    if (attendance.attendance_date == date_today) or (
                        # check is next day mid
                        mid_sec >= now_sec
                        and date_today == next_date
                    ):
                        early_out(
                            attendance=attendance,
                            start_time=start_time_sec,
                            end_time=end_time_sec,
                            shift=shift,
                        )
                elif attendance.attendance_date == date_today:
                    early_out(
                        attendance=attendance,
                        start_time=start_time_sec,
                        end_time=end_time_sec,
                        shift=shift,
                    )

        if not is_biometric_request and employee.attendance_source == "emply_portal":
            button = _portal_attendance_button("check-in")
        else:
            button = format_html(
                '<button class="oh-btn oh-btn--success-outline mr-2 employee-attendance-action" '
                'hx-get="/attendance/clock-in" hx-target="#attendance-activity-container" '
                'hx-swap="innerHTML" aria-label="{}">'
                '<ion-icon class="oh-navbar__clock-icon" name="time-outline" '
                'aria-hidden="true"></ion-icon><span class="hr-Check-In-out-text">{}</span>'
                '</button>',
                _("Check-In"),
                _("Check-In"),
            )
        return HttpResponse(
            str(button)
            + """
                <script>
                    run = 0;
                    document.title = document.title.replace(/ \\| [0-9]{2}:[0-9]{2}:[0-9]{2}$/, "");
                </script>
                """
        )
    else:
        messages.error(request, _("Check in/Check out feature is not enabled."))
        return HorillaRedirect(request)
