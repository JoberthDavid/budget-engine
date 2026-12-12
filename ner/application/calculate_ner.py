from decimal import Decimal

from ner.domain.calculator import NERCalculator
from ner.domain.station_provider import StationProviderPort


class CalculateNERService:
    """
    Serviço de aplicação responsável por:
    - ler as estações pluviométricas (cadastro do pricebook-engine);
    - executar a calculadora NER.
    """

    def __init__(self, calculator=None, station_provider: StationProviderPort | None = None):
        self.calculator = calculator or NERCalculator()
        if station_provider is None:
            from ner.adapters.pricebook_stations import PricebookStationAdapter

            station_provider = PricebookStationAdapter()
        self.station_provider = station_provider

    def execute(
        self,
        latitude,
        longitude,
        station_count=5,
        adjustment=0,
    ):
        stations = sorted(self.station_provider.list_stations(), key=lambda station: station.code)

        return self.calculator.calculate(
            latitude=Decimal(str(latitude)),
            longitude=Decimal(str(longitude)),
            stations=stations,
            station_count=station_count,
            adjustment=adjustment,
        )
