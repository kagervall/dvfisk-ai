"""Transport for the SLU DVFisk API (https://dvfisk.slu.se/api/V1).

One client serves every DVFisk dataset. The SERS methods live here today;
NORS and KUL belong in the same class because they share the session, retry
policy, streaming response handling, and error types.

The API is documented by its OpenAPI spec at
``https://dvfisk.slu.se/swagger/v1/swagger.json``. Query parameter names and
endpoint coverage here were verified against the live API; see the docstrings
for what each endpoint actually filters on.
"""
from __future__ import annotations

import json
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = "dvfisk-ai/0.1"


class DVFiskError(Exception):
    """Base exception for errors raised by the DVFisk client."""


class DVFiskResponseError(DVFiskError):
    """Raised when the DVFisk API returns an unexpected response."""


class DVFiskClient:
    DEFAULT_BASE_URL = "https://dvfisk.slu.se/api/V1"

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 120.0,
        session: requests.Session | None = None,
        retries: int = 5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

        self._owns_session = session is None
        self.session = session or self._build_session(retries)

        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        })

    @staticmethod
    def _build_session(retries: int) -> requests.Session:
        """Create a session that retries transient failures with backoff.

        The full SERS VIX report takes ~100 s to serve, so read retries matter
        as much as connection retries here.
        """
        retry = Retry(
            total=retries,
            connect=retries,
            read=retries,
            status=retries,
            backoff_factor=1.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
        session = requests.Session()
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> "DVFiskClient":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def _get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        stream: bool = False,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        cleaned = {
            key: value
            for key, value in (params or {}).items()
            if value is not None
        }

        try:
            response = self.session.get(
                url,
                params=cleaned,
                timeout=self.timeout,
                stream=stream,
            )
        except requests.RequestException as exc:
            raise DVFiskError(
                f"Request to DVFisk API failed: {url} params={cleaned}"
            ) from exc

        if response.status_code >= 400:
            # Surface the server's ProblemDetails body; a generic message hides
            # exactly the information needed to fix a bad parameter.
            body = response.text[:500].strip()
            raise DVFiskError(
                f"DVFisk API returned HTTP {response.status_code} for {url} "
                f"params={cleaned}: {body}"
            )

        try:
            if stream:
                response.raw.decode_content = True
                return json.load(response.raw)
            return response.json()
        except (ValueError, OSError) as exc:
            raise DVFiskResponseError(
                f"DVFisk API returned invalid JSON: {url}"
            ) from exc

    def _get_list(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        stream: bool = False,
    ) -> list[dict[str, Any]]:
        data = self._get(path, params=params, stream=stream)

        if not isinstance(data, list):
            raise DVFiskResponseError(
                f"Expected a JSON list from '{path}', got {type(data).__name__}"
            )

        return data

    # -----------------------------------------------------------------
    # SERS - aggregated data (one row per site)
    # -----------------------------------------------------------------

    def get_sers_aggregated_counties(self) -> list[str]:
        """Return the county (län) names that have SERS data."""
        data = self._get("sers/data-aggregerad/lan")
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of county names from "
                "'sers/data-aggregerad/lan'"
            )
        return data

    def get_sers_aggregated_basins(self) -> list[dict[str, Any]]:
        """Return main drainage basins as ``{hflodomr, huvudflodomrade}``."""
        return self._get_list("sers/data-aggregerad/huvudavrinningsomraden")

    def get_sers_aggregated_report(
        self,
        *,
        county: str | None = None,
        drainage_basin: int | None = None,
        stream_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch the aggregated SERS report.

        Args:
            county: County (län) name, sent as ``Lan``.
            drainage_basin: Main drainage basin code (``hflodomr``, e.g.
                ``79080``), sent as ``haroNr``. This is the code, not the name.
            stream_name: Watercourse name, sent as ``Vattendrag``.

        Note:
            This endpoint has no date filters. ``startdatum``/``slutdatum``
            are accepted by the server but ignored, so they are not offered
            here; use :meth:`get_sers_vix_report` for date-bounded data.
        """
        params = {
            "Lan": county,
            "haroNr": drainage_basin,
            "Vattendrag": stream_name,
        }
        return self._get_list("sers/data-aggregerad/rapport", params=params)

    # -----------------------------------------------------------------
    # SERS - VIX detail (one row per sampling occasion)
    # -----------------------------------------------------------------

    def get_sers_vix_counties(self) -> list[str]:
        """Return the county names that have SERS VIX data."""
        data = self._get("sers/data-vix/lan")
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of county names from 'sers/data-vix/lan'"
            )
        return data

    def get_sers_vix_municipalities(self, *, county: str | None = None) -> list[str]:
        """Return municipality (kommun) names, optionally within one county."""
        data = self._get("sers/data-vix/kommuner", params={"lan": county})
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of municipality names from "
                "'sers/data-vix/kommuner'"
            )
        return data

    def get_sers_vix_basins(self) -> list[dict[str, Any]]:
        """Return main drainage basins as ``{hflodomr, huvudflodomrade}``."""
        return self._get_list("sers/data-vix/huvudavrinningsomraden")

    def get_sers_vix_report(
        self,
        *,
        county: str | None = None,
        municipality: str | None = None,
        drainage_basin: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch the per-occasion SERS VIX report.

        Args:
            county: County (län) name, sent as ``lan``.
            municipality: Municipality (kommun) name, sent as ``kommun``.
            drainage_basin: Main drainage basin code, sent as ``haroNr``.
            start_date: ``YYYY-MM-DD``, sent as ``startdatum``. Works on this
                endpoint (unlike the aggregated report).
            end_date: ``YYYY-MM-DD``, sent as ``slutdatum``.

        Note:
            This endpoint has no site/stream filter. The smallest queryable
            slice is a drainage basin; use the local SQLite index from
            ``build_db.py`` to pick basins instead of downloading the full
            report (~360 MB).
        """
        params = {
            "lan": county,
            "kommun": municipality,
            "haroNr": drainage_basin,
            "startdatum": start_date,
            "slutdatum": end_date,
        }
        return self._get_list(
            "sers/data-vix/rapport",
            params=params,
            stream=True,
        )
