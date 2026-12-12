from django.db import transaction

from ner.models import (
    MowingWorkloadCalculation,
    MowingWorkloadCalculationStation,
    MowingWorkloadLocation,
)


class SaveNERCalculationService:

    @transaction.atomic
    def execute(
        self,
        result,
        location_name="",
        location_description="",
    ):
        location = MowingWorkloadLocation(
            name=location_name,
            description=location_description,
            latitude=result.latitude,
            longitude=result.longitude,
        )
        location.full_clean()
        location.save()

        calculation = MowingWorkloadCalculation(
            location=location,
            station_count=result.station_count,
            calculation_method=result.calculation_method,
            weighted_nere=result.weighted_nere,
            nerp=result.nerp,
            adjustment=result.adjustment,
            ner=result.ner,
            sum_weighted_nere=result.sum_weighted_nere,
            sum_weights=result.sum_weights,
        )

        calculation.full_clean()
        calculation.save()

        selected_stations = [
            item
            for item in result.stations
            if item.considered
        ]

        records = []

        for item in selected_stations:
            record = MowingWorkloadCalculationStation(
                calculation=calculation,
                sequence=item.sequence,
                distance_km=item.distance_km,
                weight=item.weight,
                weighted_nere=item.weighted_nere,
                station_code_snapshot=item.station_code,
                station_name_snapshot=item.station_name,
                latitude_snapshot=item.latitude,
                longitude_snapshot=item.longitude,
                nere_snapshot=item.nere,
                nd_snapshot=item.nd,
            )

            record.full_clean()
            records.append(record)

        MowingWorkloadCalculationStation.objects.bulk_create(
            records
        )

        return calculation