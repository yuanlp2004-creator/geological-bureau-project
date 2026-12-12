"""Public analysis service and algorithms; implementation is organized by responsibility."""

from .errors import AnalysisError
from .service import AnalysisService
from .algorithms import detector_window, find_detector_peak, repeat_statistics, fit_curve, evaluate_curve, legacy_gaussian
from .inputs import calculation_profile

__all__ = ['AnalysisError', 'AnalysisService', 'calculation_profile', 'detector_window', 'find_detector_peak',
           'repeat_statistics', 'fit_curve', 'evaluate_curve', 'legacy_gaussian']
