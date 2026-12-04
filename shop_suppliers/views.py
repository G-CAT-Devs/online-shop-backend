"""No delivery data is released until payment-ledger integration is reviewed."""

from django.http import Http404
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView


@method_decorator(never_cache, name="dispatch")
class OwnerDeliveryView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ["get", "head", "options"]

    def get(self, request, order_item_id):
        # Order.status alone is not proof of confirmed payment. Releasing any
        # secret requires a separately reviewed, locked ledger/status check and
        # authenticated supplier fulfillment; neither exists in this fallback.
        # Do not distinguish owner, staff, existing, or nonexistent records.
        raise Http404
