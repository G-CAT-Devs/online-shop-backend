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
    def get_user_by_phone_number(raw_phone: str) -> Optional[UserModel]:
        """
        Get user by phone number.

        Args:
            raw_phone (str): Phone number.

        Returns:
            Optional[UserModel]: User instance if found, None otherwise.
        """
        phone = normalize_iran_mobile(raw_phone)
        user = UserModel.objects.filter(phone=phone).first()
        return user

    @staticmethod
    def is_active(user: UserModel) -> bool:
        """
        Check if the user is active.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user status is ACTIVE.
        """
        return user.status == UserStatus.ACTIVE

    @staticmethod
    def is_banned(user: UserModel) -> bool:
        """
        Check if the user is banned.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user status is BANNED.
        """
        return user.status == UserStatus.BANNED

    @staticmethod
    def is_inactive(user: UserModel) -> bool:
        """
        Check if the user is inactive.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user status is INACTIVE.
        """
        return user.status == UserStatus.INACTIVE

    @staticmethod
    def is_admin(user: UserModel) -> bool:
        """
        Check if the user has admin privileges.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user role is ADMIN and is_staff is True.
        """
        return user.role == UserRole.ADMIN and user.is_staff

    @staticmethod
    def is_superuser(user: UserModel) -> bool:
        """
        Check if the user is a superuser.

        Args:
            user (UserModel): User instance.

        Returns:
            bool: True if user role is SUPERUSER, is_superuser and is_staff are True.
        """
        return user.role == UserRole.SUPERUSER and user.is_superuser and user.is_staff
