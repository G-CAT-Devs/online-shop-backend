from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

User = get_user_model()


class UserRegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(
        write_only=True, required=True, style={"input_type": "password"}
    )
    password_confirm = serializers.CharField(
        write_only=True, required=True, style={"input_type": "password"}
    )

    profile_image = serializers.ImageField(required=False, allow_null=True)

    class Meta:
        model = User
        fields = (
            "username",
            "email",
            "password",
            "password_confirm",
            "first_name",
            "last_name",
            "profile_image",
        )

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError({"password": "Password fields didn't match."})
        user = User(
            **{
                field: attrs[field]
                for field in ("username", "email", "first_name", "last_name")
                if field in attrs
            }
        )
        try:
            validate_password(attrs["password"], user=user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages}) from exc
        return attrs

    def create(self, validated_data):
        validated_data.pop("password_confirm")
        user = User.objects.create_user(**validated_data)
        return user


class MyTokenObtainPairSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        data = super().validate(attrs)

        user_data = {
            "id": self.user.id,
            "username": self.user.username,
            "email": self.user.email,
            "first_name": self.user.first_name,
            "last_name": self.user.last_name,
            "is_staff": self.user.is_staff,
            "profile_image_url": self.user.profile_image.url if self.user.profile_image else None,
        }

        data["user"] = user_data
        return data


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField(required=True, write_only=True)


class TelegramBotLoginSerializer(serializers.Serializer):
    # min/max here are a first gate; telegram.is_valid_telegram_id is the
    # authoritative strict check (shared with the widget verifier).
    telegram_id = serializers.IntegerField(required=True, min_value=1, max_value=2**63 - 1)


class TelegramWidgetSerializer(serializers.Serializer):
    # Shape-only validation. The authoritative checks (allowlisted keys,
    # scalar/no-CR-LF values, strict ints, 64-hex hash, freshness, HMAC)
    # run in telegram.verify_widget_payload on the *raw* payload, because
    # serializer coercion (e.g. "123" -> 123, 1.5 -> 1, defaults for absent
    # fields) would otherwise corrupt the HMAC canonicalization or hide
    # type confusion. All widget failures surface as a generic 401.
    id = serializers.JSONField(required=False)
    first_name = serializers.JSONField(required=False)
    last_name = serializers.JSONField(required=False)
    username = serializers.JSONField(required=False)
    photo_url = serializers.JSONField(required=False)
    auth_date = serializers.JSONField(required=False)
    hash = serializers.JSONField(required=False)
