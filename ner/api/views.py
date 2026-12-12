from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from rest_framework.decorators import (
    authentication_classes,
    permission_classes,
)

from security.authentication import ManifoldJWTAuthentication

from ner.api.permissions import HasNERCalculationsCreateScope

from ner.api.serializers import (
    NERCalculationRequestSerializer,
    NERCalculationResponseSerializer,
)
from ner.application.calculate_ner import CalculateNERService
from ner.application.save_ner_calculation import (
    SaveNERCalculationService,
)
from ner.domain.exceptions import (
    NERCalculationError,
)
from ner.domain.station_provider import StationProviderError
from ner.models import MowingWorkloadCalculation


@api_view(["POST"])
@authentication_classes([ManifoldJWTAuthentication])
@permission_classes([HasNERCalculationsCreateScope])
def create_ner_calculation(request):
    request_serializer = NERCalculationRequestSerializer(
        data=request.data,
    )

    request_serializer.is_valid(raise_exception=True)

    data = request_serializer.validated_data

    try:
        result = CalculateNERService().execute(
            latitude=data["latitude"],
            longitude=data["longitude"],
            station_count=data["station_count"],
            adjustment=data["adjustment"],
        )

        calculation = SaveNERCalculationService().execute(
            result=result,
            location_name=data["location_name"],
            location_description=data["location_description"],
        )

    except NERCalculationError as exc:
        return Response(
            {"detail": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    except StationProviderError as exc:
        return Response(
            {"detail": str(exc)},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    except DjangoValidationError as exc:
        detail = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else exc.messages
        )

        return Response(
            {"detail": detail},
            status=status.HTTP_400_BAD_REQUEST,
        )

    calculation = (
        MowingWorkloadCalculation.objects
        .select_related("location")
        .prefetch_related("stations")
        .get(pk=calculation.pk)
    )

    response_serializer = NERCalculationResponseSerializer(
        calculation,
    )

    return Response(
        response_serializer.data,
        status=status.HTTP_201_CREATED,
    )
