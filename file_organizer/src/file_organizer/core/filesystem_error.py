"""Expected filesystem failures, independent of tool response formatting."""


class FilesystemError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
