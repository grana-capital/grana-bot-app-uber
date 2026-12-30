"""Uber falsa para os testes: o mesmo `Transport` de verdade, respostas sintéticas (base do próprio projeto,
licença MIT). Nada sai do processo: nenhuma chamada de rede, nenhum carro de verdade.
"""
from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

import uber_fake_fixtures as fx

COOKIES = [
    {"name": "sid", "value": "s1", "domain": ".uber.com", "path": "/", "secure": True, "expires": 4102444800},
    {"name": "csid", "value": "c1", "domain": ".m.uber.com", "path": "/", "secure": True, "expires": 4102444800},
    {"name": "csid", "value": "c2", "domain": ".riders.uber.com", "path": "/", "secure": True, "expires": 4102444800},
    {"name": "jwt-session", "value": "j1", "domain": "m.uber.com", "path": "/", "secure": True, "expires": 4102444800},
]


class Resposta(io.BytesIO):
    def __init__(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(body)
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class FakeUber:
    """Responde por nome de operação; `override[op]` troca a resposta (dict, ou função que devolve (status, texto))."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.trip: dict[str, Any] | None = None
        self.prices: dict[str, int] = {}
        self.quote_ttl: float | None = 240
        self.override: dict[str, Any] = {}

    def answer(self, operation: str, variables: dict[str, Any]) -> Any:
        if operation in self.override:
            value = self.override[operation]
            return value(variables) if callable(value) else value
        tabela = {
            "CurrentUserRidersWeb": fx.user,
            "GetStatus": lambda: fx.status(self.trip),
            "SavedPlaces": fx.saved,
            "PudoLocationSearch": lambda: fx.search(variables.get("query", "")),
            "PudoResolveLocationPudoFragment": lambda: fx.resolve(variables),
            "Products": lambda: fx.products(self.prices, ttl=self.quote_ttl),
            "Activities": fx.activities,
            "GetTrip": fx.trip,
            "GetArrears": lambda: {"getArrears": {"hasArrears": False, "amountString": None, "tripUUID": None}},
            "GetReceipt": fx.receipt,
            "RiderCompletedTripsCount": lambda: {"riderCompletedTripsCount": 12},
            "CancellationInformation": lambda: {
                "cancellationInformation": {"title": "Cancel?", "chargeFee": "R$0", "messages": ["No fee yet"]}
            },
            "TripRequest": lambda: {"tripRequest": {"uuid": fx.TRIP, "errorCode": None, "errorKey": None}},
            "TripCancel": lambda: {"tripCancel": True},
        }
        return {"data": tabela[operation]()}

    def opener(self, jar: Any) -> Any:
        fake = self

        class Opener:
            def open(self, req: Any, timeout: float = 0) -> Resposta:
                body = json.loads(req.data)
                op, variables = body["operationName"], body.get("variables") or {}
                fake.sent.append((op, req.full_url, variables))
                answer = fake.answer(op, variables)
                if isinstance(answer, tuple):
                    status, text = answer
                    if status >= 400:
                        raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(text.encode()))
                    return Resposta(status, text.encode())
                return Resposta(200, json.dumps(answer).encode())

        return Opener()

    def ops(self) -> list[str]:
        return [op for op, _, _ in self.sent]
