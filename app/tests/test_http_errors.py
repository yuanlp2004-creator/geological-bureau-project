"""The shared HTTP adapter must preserve domain status, data and error boundaries."""

import pytest
from fastapi import HTTPException

from backend.api.errors import translate_errors
from backend.modules.acquisition import AcquisitionError
from backend.modules.analysis import AnalysisError
from backend.modules.devices import DeviceError
from backend.modules.dispersion import DispersionError
from backend.modules.legacy_migration import LegacyMigrationError
from backend.modules.methods import MethodDomainError
from backend.modules.postprocessing import PostProcessingError
from backend.modules.result_migration import ResultMigrationError
from backend.modules.sample_queues import SampleQueueError
from backend.modules.spectrum_viewer import SpectrumViewerError


@pytest.mark.parametrize(("kind", "default_status"), [
    (AcquisitionError, 422), (AnalysisError, 409), (DeviceError, 422), (DispersionError, 422),
    (LegacyMigrationError, 422), (PostProcessingError, 422), (ResultMigrationError, 400),
    (SampleQueueError, 422), (SpectrumViewerError, 404),
])
def test_domain_status_and_evidence_are_preserved(kind, default_status):
    failure = kind("invalid", "参数无效", details={"index": 0})
    with pytest.raises(HTTPException) as result, translate_errors(kind):
        raise failure
    assert result.value.status_code == default_status
    assert result.value.detail == {"code": "invalid", "message": "参数无效", "details": {"index": 0}}
    assert result.value.__cause__ is failure


def test_nested_commands_keep_method_field_errors_and_custom_status():
    with pytest.raises(HTTPException) as result, translate_errors(AcquisitionError, MethodDomainError):
        raise MethodDomainError("changed", "请重新读取", fields=["conditions"], status_code=409)
    assert result.value.status_code == 409
    assert result.value.detail == {
        "code": "changed", "message": "请重新读取", "field_errors": ["conditions"], "details": {},
    }


def test_unrelated_failures_are_not_converted_to_client_errors():
    with pytest.raises(AnalysisError), translate_errors(DispersionError, DeviceError):
        raise AnalysisError("other", "different operation")
    with pytest.raises(ValueError, match="unexpected"), translate_errors(ValueError):
        raise ValueError("unexpected")
