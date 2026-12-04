from copy import copy

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

User = get_user_model()


class UserUpdateSerializer(serializers.ModelSerializer):
    current_password = serializers.CharField(
        write_only=True, required=False, style={"input_type": "password"}
    )
    password = serializers.CharField(
        write_only=True, required=False, style={"input_type": "password"}
    )
    password_confirm = serializers.CharField(
        write_only=True, required=False, style={"input_type": "password"}
    )

    class Meta:
        model = User
        fields = (
            "username",
            "email",
            "first_name",
            "last_name",
            "profile_image",
            "current_password",
            "password",
            "password_confirm",
        )
        read_only_fields = ("username", "email")

    def validate(self, attrs):
        if "password" in attrs:
            if not self.instance.check_password(attrs.get("current_password", "")):
                raise serializers.ValidationError(
                    {"current_password": "Current password is required and must be correct."}
                )
            if attrs["password"] != attrs.get("password_confirm"):
                raise serializers.ValidationError({"password": "Password fields didn't match."})
            user = copy(self.instance)
            user.first_name = attrs.get("first_name", user.first_name)
            user.last_name = attrs.get("last_name", user.last_name)
            try:
                validate_password(attrs["password"], user=user)
            except DjangoValidationError as exc:
                raise serializers.ValidationError({"password": exc.messages}) from exc
        elif "current_password" in attrs or "password_confirm" in attrs:
            raise serializers.ValidationError({"password": "A new password is required."})
        return attrs

    def update(self, instance, validated_data):
        validated_data.pop("current_password", None)
        validated_data.pop("password_confirm", None)
        if "password" in validated_data:
            instance.set_password(validated_data.pop("password"))
        return super().update(instance, validated_data)
