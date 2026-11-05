"""Стабильные ошибки публичного контракта без секретных payloads."""


class AgentError(Exception):
    """Передавать машинный код ошибки, пригодный для безопасного retry."""

    def __init__(self, code, status=409):
        super().__init__(code)
        self.code = code
        self.status = status


def require(condition, code, status=409):
    """Остановить операцию до побочного эффекта при неверном условии."""
    if not condition:
        raise AgentError(code, status)
