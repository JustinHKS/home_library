"""Exceptions shared across services."""


class UserError(ValueError):
    """A validation error whose message is safe to show to the user (forms, CLI output).

    Routers catch it and re-render the form with the message and a 400 status.
    """
