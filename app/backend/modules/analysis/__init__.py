"""Public analysis service and algorithms; implementation is organized by responsibility."""

from .contracts import RecalculationAnalysis
from .errors import AnalysisError
from .service import AnalysisService
from .algorithms import detector_window, find_detector_peak, repeat_statistics, fit_curve, evaluate_curve, legacy_gaussian
from ..calculation_profile import calculation_profile

__all__ = ['RecalculationAnalysis', 'AnalysisError', 'AnalysisService', 'calculation_profile', 'detector_window', 'find_detector_peak',
           'repeat_statistics', 'fit_curve', 'evaluate_curve', 'legacy_gaussian']
