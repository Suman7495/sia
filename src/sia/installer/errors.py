"""Errors raised while setting Sia up."""


class SetupError(RuntimeError):
    """A setup step failed. The message says what happened and what to do about it."""


class AppNotPublished(SetupError):
    """There is no app build for this version of Sia (yet).

    Setup carries on without the app instead of failing: everything else it set up works.
    """
