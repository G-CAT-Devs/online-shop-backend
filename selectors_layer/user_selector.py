from typing import Optional
from utils import normalize_iran_mobile
from constants import UserStatus, UserRole
from apps.accounts.models import UserModel


class UserSelector:
    """
    Selector class for UserModel.
    Contains read-only methods to check user properties.
    """

    @staticmethod
    def get_by_phone(raw_phone: str) -> Optional[UserModel]:
        """
        Get user by phone number.

        Args:
            raw_phone (str): Phone number.

        Returns:
            Optional[UserModel]: User instance if found, None otherwise.
        """
        phone = normalize_iran_mobile(raw_phone)
        result = UserModel.objects.filter(phone=phone).first()
        return result

    @staticmethod
    def exists_by_phone(raw_phone: str) -> bool:
        """
        Check if user with phone number exists.

        Args:
            raw_phone (str): Phone number.

        Returns:
            bool: True if user exists, False otherwise.
        """
        phone = normalize_iran_mobile(raw_phone)
        result = UserModel.objects.filter(phone=phone).exists()
        return result

    @staticmethod
    def is_active(user: UserModel) -> bool:
        """
        Check if the user is active.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user status is ACTIVE.
        """
        result = user.status == UserStatus.ACTIVE
        return result

    @staticmethod
    def is_banned(user: UserModel) -> bool:
        """
        Check if the user is banned.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user status is BANNED.
        """
        result = user.status == UserStatus.BANNED
        return result

    @staticmethod
    def is_inactive(user: UserModel) -> bool:
        """
        Check if the user is inactive.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user status is INACTIVE.
        """
        result = user.status == UserStatus.INACTIVE
        return result

    @staticmethod
    def is_admin(user: UserModel) -> bool:
        """
        Check if the user has admin privileges.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user role is ADMIN and is_staff is True.
        """
        result = user.role == UserRole.ADMIN and user.is_staff
        return result

    @staticmethod
    def is_superuser(user: UserModel) -> bool:
        """
        Check if the user is a superuser.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user role is SUPERUSER, is_superuser and is_staff are True.
        """
        result = user.role == UserRole.SUPERUSER and user.is_superuser and user.is_staff
        return result
