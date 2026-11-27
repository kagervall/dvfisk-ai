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

    # -----------------------------------------------------------------
    # NORS - aggregated data (one row per lake site)
    # -----------------------------------------------------------------

    def get_nors_aggregated_counties(self) -> list[str]:
        """Return the county (län) names that have NORS data.

        These are the short names used by the aggregated endpoint
        (``Kalmar``), not the detail endpoint's ``Kalmar Län``.
        """
        data = self._get("nors/data-aggregerad/lan")
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of county names from "
                "'nors/data-aggregerad/lan'"
            )
        return data

    def get_nors_aggregated_basins(self) -> list[dict[str, Any]]:
        """Return main drainage basins as ``{haroNr, haro}``."""
        return self._get_list("nors/data-aggregerad/huvudavrinningsomraden")

    def get_nors_aggregated_report(
        self,
        *,
        county: str | None = None,
        drainage_basin: int | None = None,
        lake: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch the aggregated NORS report.

        Args:
            county: Short county name (``Kalmar``), sent as ``Lan``. The
                detail endpoint wants ``Kalmar Län`` instead; the two are not
                interchangeable.
            drainage_basin: Main drainage basin code, sent as ``HaroNr``.
            lake: Full lake identity (``631706-151419 Allgunnen``), sent as
                ``Sjo``.

        Note:
            This endpoint has no date filters. An unknown value returns HTTP
            200 with an empty list rather than an error, so callers must
            validate against the local index before asking for a slice.
        """
        params = {
            "Lan": county,
            "HaroNr": drainage_basin,
            "Sjo": lake,
        }
        return self._get_list("nors/data-aggregerad/rapport", params=params)

    # -----------------------------------------------------------------
    # NORS - catch detail (one row per net, species, and depth segment)
    # -----------------------------------------------------------------

    def get_nors_fangst_counties(self) -> list[str]:
        """Return the detail endpoint's county names (``Kalmar Län``)."""
        data = self._get("nors/fangst/lan")
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of county names from 'nors/fangst/lan'"
            )
        return data

    def get_nors_fangst_municipalities(
        self, *, county: str | None = None
    ) -> list[str]:
        """Return municipality (kommun) names, optionally within one county."""
        data = self._get("nors/fangst/kommuner", params={"lan": county})
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of municipality names from "
                "'nors/fangst/kommuner'"
            )
        return data

    def get_nors_fangst_waters(
        self, *, county: str | None = None, municipality: str | None = None
    ) -> list[str]:
        """Return lake/water names, optionally within a county or municipality."""
        data = self._get(
            "nors/fangst/vatten",
            params={"lan": county, "kommun": municipality},
        )
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of water names from 'nors/fangst/vatten'"
            )
        return data

    def get_nors_fangst_report(
        self,
        *,
        county: str,
        municipality: str | None = None,
        lake: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch per-net NORS catch detail.

        Args:
            county: Detail county name (``Kalmar Län``), sent as ``lan``.
                Required by the API; an unknown value returns an empty list.
            municipality: Municipality name, sent as ``kommun``. When combined
                with ``lake`` the lake must belong to that municipality,
                otherwise the API returns an empty list.
            lake: Full lake identity, sent as ``vatten``.

        Note:
            There is no year filter. The smallest useful slice is one lake;
            a whole county is 0.4-30 MB and the whole country ~274 MB.
        """
        params = {
            "lan": county,
            "kommun": municipality,
            "vatten": lake,
        }
        return self._get_list(
            "nors/fangst/rapport",
            params=params,
            stream=True,
        )

    # -----------------------------------------------------------------
    # NORS - individual fish detail (one row per fish)
    # -----------------------------------------------------------------

    def get_nors_individ_counties(self) -> list[str]:
        """Return the individual endpoint's county names (``Kalmar Län``)."""
        data = self._get("nors/individ/lan")
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of county names from 'nors/individ/lan'"
            )
        return data

    def get_nors_individ_municipalities(
        self, *, county: str | None = None
    ) -> list[str]:
        """Return municipality (kommun) names, optionally within one county."""
        data = self._get("nors/individ/kommuner", params={"lan": county})
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of municipality names from "
                "'nors/individ/kommuner'"
            )
        return data

    def get_nors_individ_waters(
        self, *, county: str | None = None, municipality: str | None = None
    ) -> list[str]:
        """Return lake/water names, optionally within a county or municipality."""
        data = self._get(
            "nors/individ/vatten",
            params={"lan": county, "kommun": municipality},
        )
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                "Expected a JSON list of water names from 'nors/individ/vatten'"
            )
        return data

    def get_nors_individ_report(
        self,
        *,
        county: str,
        municipality: str | None = None,
        lake: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch NORS individual fish lengths.

        Args:
            county: Detail county name (``Kalmar Län``), sent as ``lan``.
            municipality: Municipality name, sent as ``kommun``.
            lake: Full lake identity, sent as ``vatten``.

        Note:
            This is one row per fish, roughly 4-6x the size of the catch
            detail. Hydrate it only for length-distribution questions.
        """
        params = {
            "lan": county,
            "kommun": municipality,
            "vatten": lake,
        }
        return self._get_list(
            "nors/individ/rapport",
            params=params,
            stream=True,
        )

    # -----------------------------------------------------------------
    # KUL - coastal catch, individual sampling, and length distributions
    # -----------------------------------------------------------------

    def _get_string_list(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> list[str]:
        data = self._get(path, params=params)
        if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
            raise DVFiskResponseError(
                f"Expected a JSON list of strings from '{path}'"
            )
        return data

    def _get_int_list(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> list[int]:
        data = self._get(path, params=params)
        if not isinstance(data, list):
            raise DVFiskResponseError(
                f"Expected a JSON list from '{path}'"
            )
        try:
            return [int(value) for value in data]
        except (TypeError, ValueError) as exc:
            raise DVFiskResponseError(
                f"Expected integer years from '{path}'"
            ) from exc

    def get_kul_fangst_counties(self) -> list[str]:
        """Return the county strings used by the KUL catch endpoint."""
        return self._get_string_list("kul/fangst/lan")

    def get_kul_fangst_locations(
        self, *, county: str | None = None
    ) -> list[dict[str, Any]]:
        """Return ``{id, namn}`` locations, optionally within one county."""
        return self._get_list(
            "kul/fangst/lokaler", params={"lan": county}
        )

    def get_kul_fangst_fishing_types(
        self, *, county: str | None = None, location_id: int | None = None
    ) -> list[str]:
        """Return the fishing-type names for one location."""
        return self._get_string_list(
            "kul/fangst/fisken",
            params={"lan": county, "lokalId": location_id},
        )

    def get_kul_fangst_years(
        self,
        *,
        county: str | None = None,
        location_id: int | None = None,
        fishing: str | None = None,
    ) -> list[int]:
        """Return the years available for one location and fishing type."""
        return self._get_int_list(
            "kul/fangst/ar",
            params={
                "lan": county,
                "lokalId": location_id,
                "fiske": fishing,
            },
        )

    def get_kul_fangst_report(
        self,
        *,
        county: str,
        location_id: int,
        fishing: str,
        years: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch per-station KUL catch rows for one location and fishing type.

        Omitting ``years`` returns every year the API has for the combination.
        """
        params = {
            "lan": county,
            "lokalId": location_id,
            "fiske": fishing,
            "ar": years,
        }
        return self._get_list(
            "kul/fangst/rapport", params=params, stream=True
        )

    def get_kul_individ_counties(self) -> list[str]:
        """Return the county strings used by the KUL individual endpoint."""
        return self._get_string_list("kul/individprovtagningar/lan")

    def get_kul_individ_locations(
        self, *, county: str | None = None
    ) -> list[dict[str, Any]]:
        """Return ``{id, namn}`` locations for individual sampling."""
        return self._get_list(
            "kul/individprovtagningar/lokaler", params={"lan": county}
        )

    def get_kul_individ_fishing_types(
        self, *, county: str | None = None, location_id: int | None = None
    ) -> list[str]:
        """Return individual-sampling fishing types for one location."""
        return self._get_string_list(
            "kul/individprovtagningar/fisken",
            params={"lan": county, "lokalId": location_id},
        )

    def get_kul_individ_years(
        self,
        *,
        county: str | None = None,
        location_id: int | None = None,
        fishing: str | None = None,
    ) -> list[int]:
        """Return years available for individual sampling."""
        return self._get_int_list(
            "kul/individprovtagningar/ar",
            params={
                "lan": county,
                "lokalId": location_id,
                "fiske": fishing,
            },
        )

    def get_kul_individ_report(
        self,
        *,
        county: str,
        location_id: int,
        fishing: str,
        years: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch one row per sampled fish for a location and fishing type."""
        params = {
            "lan": county,
            "lokalId": location_id,
            "fiske": fishing,
            "ar": years,
        }
        return self._get_list(
            "kul/individprovtagningar/rapport",
            params=params,
            stream=True,
        )

    def get_kul_langd_counties(self) -> list[str]:
        """Return the county strings used by the KUL length endpoint."""
        return self._get_string_list("kul/langd/lan")

    def get_kul_langd_locations(
        self, *, county: str | None = None
    ) -> list[dict[str, Any]]:
        """Return ``{id, namn}`` locations for length data."""
        return self._get_list("kul/langd/lokaler", params={"lan": county})

    def get_kul_langd_fishing_types(
        self, *, county: str | None = None, location_id: int | None = None
    ) -> list[str]:
        """Return length-data fishing types for one location."""
        return self._get_string_list(
            "kul/langd/fisken",
            params={"lan": county, "lokalId": location_id},
        )

    def get_kul_langd_years(
        self,
        *,
        county: str | None = None,
        location_id: int | None = None,
        fishing: str | None = None,
    ) -> list[int]:
        """Return years available for length data."""
        return self._get_int_list(
            "kul/langd/ar",
            params={
                "lan": county,
                "lokalId": location_id,
                "fiske": fishing,
            },
        )

    def get_kul_langd_species(
        self,
        *,
        county: str | None = None,
        location_id: int | None = None,
        fishing: str | None = None,
        years: list[int] | None = None,
    ) -> list[str]:
        """Return species with length data for one location and fishing type."""
        return self._get_string_list(
            "kul/langd/arter",
            params={
                "lan": county,
                "lokalId": location_id,
                "fiske": fishing,
                "ar": years,
            },
        )

    def get_kul_langd_report(
        self,
        *,
        county: str,
        location_id: int,
        fishing: str,
        years: list[int] | None = None,
        species: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch aggregated length-class rows for one location and fishing type."""
        params = {
            "lan": county,
            "lokalId": location_id,
            "fiske": fishing,
            "ar": years,
            "art": species,
        }
        return self._get_list(
            "kul/langd/rapport", params=params, stream=True
        )
