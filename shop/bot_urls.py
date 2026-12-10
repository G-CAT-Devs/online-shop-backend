"""URLs for the Telegram bot, mounted at /api/v1/bot/."""

from django.urls import path

from . import bot_api

urlpatterns = [
    path("session/", bot_api.bot_session, name="bot-session"),
]
