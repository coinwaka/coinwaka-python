"""Coinwaka Pay API client (standard library only)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, Optional

DEFAULT_BASE_URL = "https://api.coinwaka.com/v1"
API_VERSION = "2026-06-01"


class CoinwakaError(Exception):
    """Raised for any non-2xx API response (the standard error envelope, spec §24)."""

    def __init__(self, status: int, body: Optional[Dict[str, Any]] = None, fallback: Optional[str] = None):
        body = body or {}
        message = body.get("message") or fallback or f"Coinwaka API error (HTTP {status})"
        super().__init__(message)
        self.type = body.get("type", "api_error")
        self.code = body.get("code")
        self.param = body.get("param")
        self.request_id = body.get("request_id")
        self.status_code = status
        self.docs_url = body.get("docs_url")


class Coinwaka:
    """Coinwaka Pay API client.

    coinwaka = Coinwaka(api_key=os.environ["COINWAKA_SECRET_KEY"])
    intent = coinwaka.payment_intents.create(
        amount="2500", currency="KES", settlement_currency="USDT",
        payment_methods=["mpesa", "card", "coinwaka_balance"],
    )
    # redirect the customer to intent["checkout_url"]
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        max_retries: int = 2,
        environment: Optional[str] = None,
    ):
        if not api_key:
            raise ValueError("Coinwaka: api_key is required.")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_retries = max(0, max_retries)
        self._environment = environment

        self.payment_intents = _PaymentIntents(self)
        self.payment_links = _PaymentLinks(self)
        self.quotes = _Quotes(self)
        self.rates = _Rates(self)
        self.auth = _Auth(self)
        self.webhooks = _Webhooks()

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        url = self._base_url + path
        if query:
            params = {k: v for k, v in query.items() if v is not None}
            if params:
                url += "?" + urllib.parse.urlencode(params)

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
            "Coinwaka-Version": API_VERSION,
            "User-Agent": "coinwaka-python/0.1.0",
        }
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        # Idempotency: explicit, or auto-generated for POSTs so a retry is safe.
        key = idempotency_key or (f"cwk_py_{uuid.uuid4().hex}" if method == "POST" else None)
        if key:
            headers["Idempotency-Key"] = key

        last_error: Optional[str] = None
        for attempt in range(self._max_retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    text = resp.read().decode("utf-8")
                    return json.loads(text) if text else {}
            except urllib.error.HTTPError as exc:
                status = exc.code
                raw = exc.read().decode("utf-8") if exc.fp else ""
                if (status == 429 or status >= 500) and attempt < self._max_retries:
                    time.sleep(0.25 * (2 ** attempt))
                    continue
                try:
                    parsed = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    parsed = {}
                raise CoinwakaError(status, parsed.get("error")) from None
            except urllib.error.URLError as exc:
                last_error = str(exc.reason)
                if attempt < self._max_retries:
                    time.sleep(0.25 * (2 ** attempt))
                    continue
                raise CoinwakaError(0, None, f"Coinwaka: request failed ({last_error})") from None
        raise CoinwakaError(0, None, f"Coinwaka: request failed ({last_error})")


class _PaymentIntents:
    def __init__(self, client: Coinwaka):
        self._c = client

    def create(self, *, idempotency_key: Optional[str] = None, **params: Any) -> Dict[str, Any]:
        return self._c.request("POST", "/payment-intents", body=params, idempotency_key=idempotency_key)

    def retrieve(self, intent_id: str) -> Dict[str, Any]:
        return self._c.request("GET", f"/payment-intents/{urllib.parse.quote(intent_id)}")

    def list(self, **params: Any) -> Dict[str, Any]:
        return self._c.request("GET", "/payment-intents", query=params)

    def cancel(self, intent_id: str) -> Dict[str, Any]:
        return self._c.request("POST", f"/payment-intents/{urllib.parse.quote(intent_id)}/cancel")

    def refund_request(self, intent_id: str, *, reason: Optional[str] = None) -> Dict[str, Any]:
        return self._c.request(
            "POST",
            f"/payment-intents/{urllib.parse.quote(intent_id)}/refund-request",
            body={"reason": reason} if reason is not None else {},
        )


class _PaymentLinks:
    def __init__(self, client: Coinwaka):
        self._c = client

    def create(self, *, idempotency_key: Optional[str] = None, **params: Any) -> Dict[str, Any]:
        return self._c.request("POST", "/payment-links", body=params, idempotency_key=idempotency_key)

    def retrieve(self, link_id: str) -> Dict[str, Any]:
        return self._c.request("GET", f"/payment-links/{urllib.parse.quote(link_id)}")


class _Quotes:
    def __init__(self, client: Coinwaka):
        self._c = client

    def create(self, **params: Any) -> Dict[str, Any]:
        return self._c.request("POST", "/quotes", body=params)


class _Rates:
    def __init__(self, client: Coinwaka):
        self._c = client

    def retrieve(self) -> Dict[str, Any]:
        return self._c.request("GET", "/rates")


class _Auth:
    def __init__(self, client: Coinwaka):
        self._c = client

    def verify(self) -> Dict[str, Any]:
        return self._c.request("GET", "/auth/verify")


class _Webhooks:
    def verify(
        self,
        payload: Any,
        signature: str,
        timestamp: str,
        secret: str,
        tolerance_sec: int = 300,
    ) -> Dict[str, Any]:
        """Verify a webhook signature and return the decoded event.

        HMAC-SHA256 (hex) over ``<timestamp>.<rawBody>``. Pass the RAW body
        (str or bytes). Raises CoinwakaError on a bad signature or stale timestamp.
        """
        raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        try:
            ts = int(timestamp)
        except (TypeError, ValueError):
            raise CoinwakaError(400, {"code": "invalid_signature", "message": "Bad timestamp."}) from None
        if ts <= 0 or abs(time.time() - ts) > tolerance_sec:
            raise CoinwakaError(400, {"code": "invalid_signature", "message": "Timestamp outside tolerance."})
        message = f"{timestamp}.".encode("utf-8") + raw
        expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise CoinwakaError(400, {"code": "invalid_signature", "message": "Signature mismatch."})
        return json.loads(raw.decode("utf-8"))
