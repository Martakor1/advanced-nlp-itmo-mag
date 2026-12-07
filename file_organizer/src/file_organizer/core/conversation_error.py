"""Conversation failures that are safe to display to the user."""


class ConversationError(Exception):
    """An interrupted or failed agent turn with a message safe to display."""
