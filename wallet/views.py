from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response

from common.utils.mixins import FieldFilterOverviewMixin

from .models import Wallet
from .serializers import WalletAdjustSerializer, WalletSerializer, WalletTransactionSerializer
from .services import WalletError, adjust_balance, get_wallet


class MyWalletView(viewsets.GenericViewSet):
    """GET /api/v1/wallet/ - the caller's wallet."""

    permission_classes = [IsAuthenticated]
    serializer_class = WalletSerializer

    def list(self, request):
        wallet = get_wallet(request.user)
        return Response(WalletSerializer(wallet).data)

    @action(detail=False, methods=["get"])
    def transactions(self, request):
        wallet = get_wallet(request.user)
        page = self.paginate_queryset(wallet.transactions.all())
        data = WalletTransactionSerializer(page, many=True).data
        return self.get_paginated_response(data)


class StaffWalletViewSet(FieldFilterOverviewMixin, viewsets.ReadOnlyModelViewSet):
    """Staff view of every customer wallet plus a guarded balance adjustment."""

    permission_classes = [IsAuthenticated, IsAdminUser]
    queryset = Wallet.objects.select_related("user").order_by("-updated_at")
    serializer_class = WalletSerializer
    http_method_names = ["get", "post", "head", "options"]

    @action(detail=True, methods=["post"])
    def adjust(self, request, pk=None):
        wallet = self.get_object()
        serializer = WalletAdjustSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            entry = adjust_balance(
                wallet=wallet,
                amount=serializer.validated_data["amount"],
                kind=serializer.validated_data["kind"],
                note=serializer.validated_data["note"],
                actor=request.user,
            )
        except WalletError as exc:
            return Response(
                {"detail": exc.messages[0]}, status=status.HTTP_400_BAD_REQUEST
            )
        return Response(WalletTransactionSerializer(entry).data, status=status.HTTP_201_CREATED)
