"""Notification provider ports, fail-closed defaults, and test fixtures (Plan 4)."""
from __future__ import annotations

from .ports import (
    ClosedEmailProvider,
    ClosedNotificationSender,
    ClosedPushProvider,
    EmailProviderPort,
    NotificationSenderPort,
    PushProviderPort,
    SendError,
    SendReceipt,
    PRODUCTION_EMAIL_PROVIDER,
    PRODUCTION_PUSH_PROVIDER,
    PRODUCTION_SENDER,
)

__all__ = [
    "EmailProviderPort",
    "PushProviderPort",
    "NotificationSenderPort",
    "SendError",
    "SendReceipt",
    "ClosedEmailProvider",
    "ClosedPushProvider",
    "ClosedNotificationSender",
    "PRODUCTION_EMAIL_PROVIDER",
    "PRODUCTION_PUSH_PROVIDER",
    "PRODUCTION_SENDER",
]
