"""Internal transcription failures.

Kept out of ``app/services`` on purpose: these are mapped to the
``TranscriptionErrorCode`` enum before anything user-visible is stored, so
they must not look like HTTP domain errors to the error-detail contract test.
"""


class AudioSplitError(Exception):
    """ffmpeg could not produce chunks from the source recording."""


class AudioChunkTooLarge(Exception):
    """A produced chunk still exceeds the configured provider upload cap."""


class TranscriptionOutputError(Exception):
    """The correction pass returned unusable output (wrong shape/count)."""
