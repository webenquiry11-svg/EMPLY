from datetime import datetime, time, timezone as datetime_timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from attendance.models import AttendanceActivity
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core import signing
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from PIL import Image

from attendance.views.clock_in_out import (
    _attendance_capture_proof,
    _parse_attendance_location,
    _reverse_geocode_location,
)


class AttendanceCaptureValidationTests(SimpleTestCase):
    def test_activity_clock_in_uses_local_time_from_recorded_timestamp(self):
        activity = AttendanceActivity(
            clock_in=time(3, 55),
            in_datetime=datetime(
                2026,
                11,
                25,
                3,
                55,
                tzinfo=datetime_timezone.utc,
            ),
        )

        with timezone.override("Asia/Kolkata"):
            self.assertEqual(activity.local_clock_in, time(9, 25))

    def make_jpeg(self):
        image_bytes = BytesIO()
        Image.new("RGB", (2, 2), color="white").save(image_bytes, format="JPEG")
        return SimpleUploadedFile(
            "attendance.jpg", image_bytes.getvalue(), content_type="image/jpeg"
        )

    def make_request(
        self,
        *,
        photo=None,
        accuracy="12.5",
        location_name="Example Road, Example City",
    ):
        files = {"attendance_photo": photo} if photo else {}
        employee = SimpleNamespace(pk=17)
        location_values = {
            "latitude": "37.7749",
            "longitude": "-122.4194",
            "accuracy": accuracy,
            "location_name": location_name,
            "employee_id": employee.pk,
        }
        return SimpleNamespace(
            FILES=files,
            POST={
                "latitude": location_values["latitude"],
                "longitude": location_values["longitude"],
                "accuracy": location_values["accuracy"],
                "location_proof": signing.dumps(
                    location_values,
                    salt="attendance.location-name",
                ),
            },
            user=SimpleNamespace(employee_get=employee),
        )

    def test_capture_proof_requires_a_photo(self):
        proof, error = _attendance_capture_proof(self.make_request())

        self.assertIsNone(proof)
        self.assertIsNotNone(error)

    def test_capture_proof_accepts_valid_photo_and_location(self):
        photo = self.make_jpeg()
        proof, error = _attendance_capture_proof(self.make_request(photo=photo))

        self.assertIsNone(error)
        self.assertIs(proof["photo"], photo)
        self.assertEqual(str(proof["latitude"]), "37.7749")
        self.assertEqual(str(proof["longitude"]), "-122.4194")
        self.assertEqual(proof["location_name"], "Example Road, Example City")

    def test_capture_proof_accepts_500_meter_location_accuracy(self):
        photo = self.make_jpeg()
        proof, error = _attendance_capture_proof(
            self.make_request(photo=photo, accuracy="500")
        )

        self.assertIsNone(error)
        self.assertEqual(str(proof["accuracy"]), "500")

    def test_capture_proof_accepts_location_when_place_name_is_unavailable(self):
        proof, error = _attendance_capture_proof(
            self.make_request(
                photo=self.make_jpeg(),
                accuracy="500",
                location_name="",
            )
        )

        self.assertIsNone(error)
        self.assertEqual(proof["location_name"], "")

    def test_capture_proof_rejects_location_accuracy_over_1000_meters(self):
        proof, error = _attendance_capture_proof(
            self.make_request(photo=self.make_jpeg(), accuracy="1000.01")
        )

        self.assertIsNone(proof)
        self.assertIsNotNone(error)

    def test_location_parser_accepts_500_meter_accuracy(self):
        location, error = _parse_attendance_location(
            {"latitude": "28.6139", "longitude": "77.2090", "accuracy": "500"}
        )

        self.assertIsNone(error)
        self.assertEqual(str(location["accuracy"]), "500")

    def test_reverse_geocoder_returns_mapped_place_name(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"display_name":"Example Road, Example City"}'
        )
        opener = MagicMock()
        opener.open.return_value = response
        with (
            override_settings(
                ATTENDANCE_REVERSE_GEOCODER_URL="http://nominatim:8080/reverse"
            ),
            patch(
                "attendance.views.clock_in_out.build_opener",
                return_value=opener,
            ) as build_opener,
        ):
            place_name, error = _reverse_geocode_location(
                {
                    "latitude": 28.6139,
                    "longitude": 77.2090,
                    "accuracy": 8,
                }
            )

        self.assertIsNone(error)
        self.assertEqual(place_name, "Example Road, Example City")
        build_opener.assert_called_once()

    def test_reverse_geocoder_rejects_country_only_result(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"display_name":"India","category":"place","type":"country"}'
        )
        opener = MagicMock()
        opener.open.return_value = response
        with (
            override_settings(
                ATTENDANCE_REVERSE_GEOCODER_URL="http://nominatim:8080/reverse"
            ),
            patch(
                "attendance.views.clock_in_out.build_opener",
                return_value=opener,
            ),
        ):
            place_name, error = _reverse_geocode_location(
                {
                    "latitude": 30.3165,
                    "longitude": 78.0322,
                    "accuracy": 8,
                }
            )

        self.assertIsNone(place_name)
        self.assertIn("No mapped place name", str(error))

    @override_settings(
        ATTENDANCE_REVERSE_GEOCODER_URL="https://nominatim.openstreetmap.org/reverse"
    )
    def test_reverse_geocoder_rejects_external_service_urls(self):
        with patch("attendance.views.clock_in_out.build_opener") as build_opener:
            place_name, error = _reverse_geocode_location(
                {"latitude": 28.6139, "longitude": 77.2090, "accuracy": 8}
            )

        self.assertIsNone(place_name)
        self.assertIsNotNone(error)
        build_opener.assert_not_called()

    @override_settings(
        ATTENDANCE_REVERSE_GEOCODER_URL="http://127.0.0.1:8081/reverse"
    )
    def test_reverse_geocoder_connection_failure_is_reported_for_fallback(self):
        opener = MagicMock()
        opener.open.side_effect = URLError("Connection refused")
        with patch(
            "attendance.views.clock_in_out.build_opener",
            return_value=opener,
        ):
            place_name, error = _reverse_geocode_location(
                {"latitude": 28.6139, "longitude": 77.2090, "accuracy": 500}
            )

        self.assertIsNone(place_name)
        self.assertIn("Could not find a place name", str(error))

    def test_location_parser_rejects_out_of_range_coordinates(self):
        location, error = _parse_attendance_location(
            {"latitude": "91", "longitude": "0", "accuracy": "5"}
        )

        self.assertIsNone(location)
        self.assertIsNotNone(error)
