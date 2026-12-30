"""The upload page's request payload, fed to the real API (#453).

The page is rendered under the Streamlit stub with every widget "filled in";
whatever it posts is replayed against the HTTP API. A field the validator or
the database requires but the page does not send shows up as a failed upload.
"""

import gzip
import io
import sys
from datetime import date

import httpx
import pytest
from test_streamlit_pages import FakeApiClient, SimpleStreamlit, _reload_page
from test_upload_hardening import _cleanup, local_storage  # noqa: F401

from backend.validator import (
    VALID_EXPERIMENT_TYPES,
    VALID_PLATFORMS,
    VALID_SECTORS,
    VALID_SOURCE_TYPES,
    VALID_WASTEWATER_SAMPLE_TYPES,
)
from frontend.lib import api as api_mod

FILLED = {
    "sample_id": "HARD-PAGE",
    "organism_name": "Salmonella enterica",
    "date_collected": date(2026, 1, 15),
    "date_sequenced": date(2026, 1, 17),
    "collection_location_country": "United States",
    "sequencing_platform": "Illumina",
    "type_of_experiment": "WGS",
    "sequencing_lab": "Example Sequencing Lab",
    "collection_facility": "Example Hospital",
    "library_preparation_method": "Nextera XT",
    "sequencing_protocol": "https://www.protocols.io/view/example",
    "lab_id": 1,
    "project_id": 1,
    # Source-type specific
    "external_case_id": "CASE-1",
    "biospecimen_type": "stool",
    "reason_for_collection": "clinical; surveillance",
    "host_disease": "salmonellosis",
    "host_species": "Canis lupus familiaris",
    "livestock_products": "milk; meat",
    "vector_species": "Aedes aegypti",
    "population_served": 5000,
    "sample_type": "grab",
    "sample_matrix": "raw wastewater",
    "pretreatment": "none",
    "concentration_method": "PEG precipitation",
    "flow_rate_mgd": 1.5,
    "water_temperature_c": 12.0,
    "turbidity_ntu": 3.0,
    "ph": 7.0,
    "salinity_ppm": 0.0,
    "air_source": "indoor",
    "airflow_rate_m3_s": 0.5,
    "pm25_ug_m3": 5.0,
    "pm10_ug_m3": 9.0,
    "soil_site_type": "agricultural",
    "sample_depth_cm": "10",
    "indoor_space": "clinic",
    "indoor_surface": "countertop",
    "surface_material": "stainless steel",
    "food_location_type": "retail",
    "food_product_type": "leafy greens",
    "plant_species": "Lactuca sativa",
    "produce_water_source": "well",
    "near_animal_agriculture": "No",
}

WIDGETS = {"text_input", "text_area", "selectbox", "date_input", "number_input", "file_uploader"}


class _Upload(io.BytesIO):
    def __init__(self, name: str) -> None:
        super().__init__(gzip.compress(b"@read1\nACGT\n+\nIIII\n"))
        self.name = name


class FilledStreamlit(SimpleStreamlit):
    """A submitter who fills every widget the page shows and presses submit."""

    def __init__(self, filled: dict) -> None:
        super().__init__()
        self.filled = {f"upload.{k}": v for k, v in filled.items()}
        self.filled["upload.fastq_r1"] = _Upload("HARD-PAGE_R1.fastq.gz")
        self.filled["upload.fastq_r2"] = _Upload("HARD-PAGE_R2.fastq.gz")
        self.offered: dict[str, tuple] = {}
        self.errors: list[str] = []

    def error(self, message, *a, **kw) -> None:
        self.errors.append(message)

    def form_submit_button(self, *a, **kw) -> bool:
        return True

    def __getattr__(self, name):
        if name not in WIDGETS:
            return super().__getattr__(name)

        def widget(label, *a, **kw):
            key = kw.get("key")
            options = kw.get("options") or (a[0] if a else None)
            if name == "selectbox":
                self.offered[key] = tuple(options)
            if key in self.filled:
                return self.filled[key]
            if name == "selectbox":
                return options[0]
            return "" if name.startswith("text") else kw.get("value")

        return widget


class CapturingClient(FakeApiClient):
    posted: dict | None = None

    def post(self, path, json_body=None, params=None, files=None, data=None):
        self.posted = {"path": path, "files": files, "data": data}
        return {"sample_id": "HARD-PAGE", "id": 1}


@pytest.fixture(autouse=True)
def clean_samples():
    _cleanup()
    yield
    _cleanup()


@pytest.fixture
def submit(monkeypatch):
    """Render the page once as a submitter; returns (streamlit, client)."""

    def _submit(**overrides):
        st = FilledStreamlit({**FILLED, **overrides})
        client = CapturingClient()
        monkeypatch.setitem(sys.modules, "streamlit", st)
        monkeypatch.setattr(api_mod, "get_client", lambda: client)
        monkeypatch.delitem(sys.modules, "frontend.components.badges", raising=False)
        _reload_page("frontend.pages.upload")
        return st, client

    return _submit


def test_page_offers_exactly_what_the_validator_accepts(submit):
    st, _ = submit()
    assert sorted(st.offered["upload.source_type"]) == sorted(VALID_SOURCE_TYPES)
    assert sorted(st.offered["upload.sequencing_platform"]) == sorted(VALID_PLATFORMS)
    assert sorted(st.offered["upload.type_of_experiment"]) == sorted(VALID_EXPERIMENT_TYPES)
    assert sorted(st.offered["upload.sector"]) == sorted(["", *VALID_SECTORS])
    st, _ = submit(source_type="Wastewater")
    assert sorted(st.offered["upload.sample_type"]) == sorted(["", *VALID_WASTEWATER_SAMPLE_TYPES])


@pytest.mark.parametrize("source_type", sorted(VALID_SOURCE_TYPES))
@pytest.mark.asyncio
@pytest.mark.usefixtures("local_storage")
async def test_page_payload_is_accepted_by_the_api(client, submit, source_type):
    st, ui = submit(source_type=source_type)
    assert st.errors == []
    assert ui.posted["path"] == "/api/v1/ingest/upload"

    resp = await client.post(ui.posted["path"], data=ui.posted["data"], files=ui.posted["files"])

    assert resp.status_code == 201, resp.text
    saved = (await client.get(f"/api/v1/samples/{resp.json()['data']['id']}")).json()["data"]
    assert saved["source_type"] == source_type
    assert [f["read_direction"] for f in resp.json()["data"]["files"]] == ["R1", "R2"]
    if source_type == "Wastewater":
        assert saved["sample_type_ww"] == "grab"


def test_page_names_the_missing_fields_and_sends_nothing(submit):
    st, ui = submit(date_sequenced=None, source_type="Human", host_disease="")
    assert ui.posted is None
    (message,) = st.errors
    assert "Date sequenced" in message
    assert "Host disease" in message


@pytest.mark.parametrize(("files", "read_timeout"), [(None, 20.0), ({"f": ("n", b"x")}, None)])
def test_api_client_does_not_time_out_an_upload(monkeypatch, files, read_timeout):
    seen = {}

    class _Client:
        def __init__(self, *, timeout, **kw):
            seen["timeout"] = httpx.Timeout(timeout)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def request(self, method, url, **kw):
            return httpx.Response(200, json={"success": True, "data": {}})

    monkeypatch.setattr(api_mod.httpx, "Client", _Client)
    api_mod.ApiClient().post("/api/v1/ingest/upload", files=files)

    assert seen["timeout"].read == read_timeout
    assert seen["timeout"].write == read_timeout
    assert seen["timeout"].connect == 20.0
