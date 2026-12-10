"""Owner-only delivery endpoint.

Answers 404 for everybody who is not the buyer of a paid order item, including
staff: existence itself is information.
"""

from django.http import Http404
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import delivery


@method_decorator(never_cache, name="dispatch")
class OwnerDeliveryView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "head", "options"]

    def get(self, request, order_item_id):
        try:
            data = delivery.read_delivery(order_item_id, request.user)
        except delivery.NotOwner:
            # Same answer for "not yours", "not paid" and "does not exist".
            raise Http404 from None
        except delivery.DeliveryError:
            return Response(
                {"detail": "The delivery could not be read."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(data)
