from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient
from types import SimpleNamespace

from ner.models import (
    MowingWorkloadCalculation,
    MowingWorkloadCalculationStation,
    MowingWorkloadLocation,
)
from ner.tests.stations import station, use_stations


class NERCalculationAPITestCase(TestCase):

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(
                is_authenticated=True,
                is_anonymous=False,
                username="user:test",
            ),
            token={
                "sub": "user:test",
                "scope": [
                    "ner:calculations:create",
                ],
            },
        )

        self.stations = use_stations(self, [station(i) for i in range(1, 6)])

        self.payload = {
            "latitude": "-15.780000",
            "longitude": "-47.930000",
            "station_count": 5,
            "adjustment": 0,
            "location_name": "Trecho de teste",
            "location_description": "Localização de teste",
        }

    def test_create_calculation_returns_persisted_result(self):
        response = self.client.post(
            "/ner/calculations",
            data=self.payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201)

        data = response.json()

        self.assertIn("id", data)
        self.assertIn("location", data)
        self.assertIn("stations", data)

        self.assertEqual(data["location"]["name"], "Trecho de teste")
        self.assertEqual(data["station_count"], 5)
        self.assertEqual(data["ner"], 4)
        self.assertEqual(len(data["stations"]), 5)

        self.assertEqual(
            MowingWorkloadCalculation.objects.count(),
            1,
        )

        self.assertEqual(
            MowingWorkloadLocation.objects.count(),
            1,
        )

        self.assertEqual(
            MowingWorkloadCalculationStation.objects.count(),
            5,
        )

    def test_create_calculation_uses_default_parameters(self):
        payload = {
            "latitude": "-15.780000",
            "longitude": "-47.930000",
        }

        response = self.client.post(
            "/ner/calculations",
            data=payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201)

        data = response.json()

        self.assertEqual(data["station_count"], 5)
        self.assertEqual(data["adjustment"], 0)

    def test_create_calculation_applies_adjustment(self):
        payload = {
            **self.payload,
            "adjustment": 1,
        }

        response = self.client.post(
            "/ner/calculations",
            data=payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201)

        data = response.json()

        self.assertEqual(data["adjustment"], 1)
        self.assertEqual(data["ner"], 5)

    def test_invalid_latitude_returns_400(self):
        payload = {
            **self.payload,
            "latitude": "-95.000000",
        }

        response = self.client.post(
            "/ner/calculations",
            data=payload,
            format="json",
        )

        self.assertEqual(response.status_code, 400)

        self.assertEqual(
            MowingWorkloadCalculation.objects.count(),
            0,
        )

    def test_invalid_station_count_returns_400(self):
        payload = {
            **self.payload,
            "station_count": 6,
        }

        response = self.client.post(
            "/ner/calculations",
            data=payload,
            format="json",
        )

        self.assertEqual(response.status_code, 400)

        self.assertEqual(
            MowingWorkloadCalculation.objects.count(),
            0,
        )

    def test_insufficient_stations_returns_400_without_persistence(self):
        self.stations[:] = [s for s in self.stations if s.code not in ("ST4", "ST5")]

        response = self.client.post(
            "/ner/calculations",
            data=self.payload,
            format="json",
        )

        self.assertEqual(response.status_code, 400)

        self.assertEqual(
            MowingWorkloadCalculation.objects.count(),
            0,
        )

        self.assertEqual(
            MowingWorkloadLocation.objects.count(),
            0,
        )

    def test_calculation_response_contains_station_snapshots(self):
        response = self.client.post(
            "/ner/calculations",
            data=self.payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201)

        station_data = response.json()["stations"][0]

        expected_fields = {
            "sequence",
            "station_code",
            "station_name",
            "latitude",
            "longitude",
            "nere",
            "nd",
            "distance_km",
            "weight",
            "weighted_nere",
        }

        self.assertEqual(
            set(station_data.keys()),
            expected_fields,
        )

        self.assertEqual(
            station_data["nere"],
            "3.50",
        )

    def test_station_changes_do_not_modify_calculation_snapshots(self):
        response = self.client.post(
            "/ner/calculations",
            data=self.payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201)

        calculation = MowingWorkloadCalculation.objects.get(
            pk=response.json()["id"]
        )

        record = MowingWorkloadCalculationStation.objects.get(
            calculation=calculation,
            station_code_snapshot="ST1",
        )

        original_name = record.station_name_snapshot
        original_nere = record.nere_snapshot
        original_latitude = record.latitude_snapshot
        original_nd = record.nd_snapshot
        self.assertEqual((original_nere, original_nd), (Decimal("3.50"), Decimal("0.025430")))

        # O cadastro do pricebook-engine muda depois do cálculo.
        self.stations[0] = station(1, nere="5.50", nd="0.050000")

        record.refresh_from_db()

        self.assertEqual(
            record.station_name_snapshot,
            original_name,
        )

        self.assertEqual(
            record.nere_snapshot,
            original_nere,
        )

        self.assertEqual(
            record.latitude_snapshot,
            original_latitude,
        )

        self.assertEqual(
            record.nd_snapshot,
            original_nd,
        )