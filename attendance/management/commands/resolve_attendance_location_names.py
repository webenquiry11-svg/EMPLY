from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from attendance.models import AttendanceActivity
from attendance.views.clock_in_out import _reverse_geocode_location


class Command(BaseCommand):
    help = "Resolve saved attendance coordinates that do not yet have place names."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help="Maximum number of attendance activities to process (default: 100).",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        if limit < 1:
            raise CommandError("--limit must be a positive number.")

        activities = AttendanceActivity.objects.filter(
            Q(
                check_in_location_name="",
                check_in_latitude__isnull=False,
                check_in_longitude__isnull=False,
            )
            | Q(
                check_out_location_name="",
                check_out_latitude__isnull=False,
                check_out_longitude__isnull=False,
            )
        ).order_by("pk")[:limit]
        updated = 0

        for activity in activities:
            for prefix in ("check_in", "check_out"):
                name_field = f"{prefix}_location_name"
                if getattr(activity, name_field):
                    continue
                location = {
                    "latitude": getattr(activity, f"{prefix}_latitude"),
                    "longitude": getattr(activity, f"{prefix}_longitude"),
                    "accuracy": getattr(activity, f"{prefix}_accuracy") or 0,
                }
                if location["latitude"] is None or location["longitude"] is None:
                    continue
                location_name, error = _reverse_geocode_location(location)
                if error:
                    raise CommandError(
                        f"Could not resolve attendance activity {activity.pk}: {error}"
                    )
                setattr(activity, name_field, location_name)
                activity.save(update_fields=[name_field])
                updated += 1

        self.stdout.write(
            self.style.SUCCESS(f"Resolved {updated} attendance place name(s).")
        )
