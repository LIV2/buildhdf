"""Exceptions used by the parser and interpreter.

Installer error codes:
1 user abort, 2 out of memory, 3 script error, 4 DOS error, 5 bad parameter.
"""

ERR_ABORT = 1
ERR_NOMEM = 2
ERR_SCRIPT = 3
ERR_DOS = 4
ERR_BADPARM = 5


class ParseError(Exception):
    def __init__(self, msg, line=None):
        self.line = line
        super().__init__(f"line {line}: {msg}" if line else msg)


class ScriptError(Exception):
    """A runtime error, catchable by (trap) and handled by (onerror)."""

    def __init__(self, code, msg, line=None):
        self.code = code
        self.msg = msg
        self.line = line
        super().__init__(f"line {line}: {msg}" if line else msg)


class ScriptAbort(ScriptError):
    """(abort ...) or the user cancelling: error code 1."""

    def __init__(self, msg, line=None):
        super().__init__(ERR_ABORT, msg, line)


class ScriptExit(Exception):
    """(exit ...): normal termination, onerror is not run."""

    def __init__(self, msg="", quiet=False):
        self.msg = msg
        self.quiet = quiet
        super().__init__(msg)
