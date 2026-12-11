"""Read-only ProjectX/TopstepX data adapter for a LOCAL personal computer.

Never deploy ProjectX API credentials to Render or another remote server.
This adapter intentionally exposes no order-placement methods.
"""
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict


BASE_URL = "https://api.topstepx.com"


class ProjectXError(RuntimeError):
    pass


class ProjectXReadOnly:
    def __init__(self, username: str = "", api_key: str = "", live: bool = False):
        self.username = username or os.getenv("PROJECTX_USERNAME", "")
        self.api_key = api_key or os.getenv("PROJECTX_API_KEY", "")
        self.live = live
        self.token = None

    def _post(self, path: str, payload: Dict[str, Any], authenticated: bool = True):
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if authenticated:
            if not self.token:
                raise ProjectXError("Not authenticated. Call login() first.")
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(
            BASE_URL + path,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ProjectXError(f"ProjectX HTTP {exc.code} on {path}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ProjectXError(f"ProjectX request failed on {path}: {exc}") from exc
        if not result.get("success", False):
            raise ProjectXError(
                f"ProjectX rejected {path}: errorCode={result.get('errorCode')} "
                f"message={result.get('errorMessage')}"
            )
        return result

    def login(self):
        if not self.username or not self.api_key:
            raise ProjectXError(
                "Set PROJECTX_USERNAME and PROJECTX_API_KEY in the LOCAL computer environment."
            )
        result = self._post(
            "/api/Auth/loginKey",
            {"userName": self.username, "apiKey": self.api_key},
            authenticated=False,
        )
        self.token = result.get("token")
        if not self.token:
            raise ProjectXError("Authentication response did not include a session token.")
        return {"authenticated": True, "token_expires_in_hours": 24}

    def accounts(self):
        result = self._post("/api/Account/search", {"onlyActiveAccounts": True})
        return result.get("accounts", [])

    def search_ym_contracts(self):
        result = self._post(
            "/api/Contract/search",
            {"live": self.live, "searchText": "YM"},
        )
        contracts = result.get("contracts", [])
        return [
            item for item in contracts
            if item.get("activeContract") and (
                str(item.get("name", "")).startswith("YM")
                or "E-mini Dow" in str(item.get("description", ""))
            )
        ]

    def retrieve_5m_bars(self, contract_id: str, limit: int = 250):
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=5)
        result = self._post(
            "/api/History/retrieveBars",
            {
                "contractId": contract_id,
                "live": self.live,
                "startTime": start.isoformat().replace("+00:00", "Z"),
                "endTime": now.isoformat().replace("+00:00", "Z"),
                "unit": 2,
                "unitNumber": 5,
                "limit": min(max(int(limit), 50), 2000),
                "includePartialBar": False,
            },
        )
        bars = result.get("bars", [])
        # Gateway examples are newest-first; strategy input must be oldest-first.
        return sorted(bars, key=lambda bar: bar["t"])

    def connection_check(self):
        if not self.token:
            self.login()
        accounts = self.accounts()
        contracts = self.search_ym_contracts()
        return {
            "authenticated": True,
            "account_count": len(accounts),
            "accounts": [
                {"id": a.get("id"), "name": a.get("name"), "canTrade": a.get("canTrade")}
                for a in accounts
            ],
            "active_ym_contracts": contracts,
            "live_data": self.live,
            "order_execution_available_in_this_adapter": False,
        }
