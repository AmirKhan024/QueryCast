"""Reference server: when do two database servers produce the same plans?"""

from querycast.workload.fingerprint import describe_server, major_version, plan_mismatches
from tests.unit.service_fakes import REFERENCE, REFERENCE_SETTINGS


def test_major_version():
    assert major_version("18.7 (Debian 18.7-1.pgdg13+5)") == "18"
    assert major_version("17.2") == "17"
    assert major_version("") == ""


def test_hardware_and_non_plan_settings_do_not_matter():
    settings = {**REFERENCE_SETTINGS, "shared_buffers": "128MB", "max_parallel_workers": "2"}
    assert plan_mismatches(REFERENCE, "18.1", settings) == []


def test_plan_settings_and_major_version_matter():
    settings = {**REFERENCE_SETTINGS, "work_mem": "64MB"}
    out = plan_mismatches(REFERENCE, "17.4", settings)
    assert out == ["PostgreSQL 17 vs 18", "work_mem = 64MB (reference: 4MB)"]


def test_missing_settings_count_as_mismatch():
    assert len(plan_mismatches(REFERENCE, "18.0", {})) == len(REFERENCE_SETTINGS)


def test_description():
    text = describe_server(
        {"cpu_count": 2, "cpu_model": "Xeon", "mem_total_kb": 8 * 1024**2, "version": "18.7"},
        "AWS m7i-flex.large",
    )
    assert text == "AWS m7i-flex.large (2 vCPUs, Xeon, 8 GB RAM; PostgreSQL 18)"
    assert describe_server({}) == "unknown hardware; PostgreSQL "
