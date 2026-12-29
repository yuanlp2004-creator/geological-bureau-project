"""Public analysis service and algorithms; implementation is organized by responsibility."""

from .contracts import RecalculationAnalysis
from .errors import AnalysisError
from .rules import quantitation_error
from .curve_range import curve_range_status
from .service import AnalysisService
from .work_files import open_analysis, write_analysis
from .curves import CurveService as _CurveService
from .algorithms import detector_window, find_detector_peak, repeat_statistics, fit_curve, evaluate_curve, legacy_gaussian
from ..calculation_profile import calculation_profile

method_curve_options = _CurveService.method_curve_options

__all__ = ['method_curve_options', 'RecalculationAnalysis', 'AnalysisError', 'AnalysisService', 'calculation_profile', 'detector_window', 'find_detector_peak',
           'repeat_statistics', 'fit_curve', 'evaluate_curve', 'legacy_gaussian', 'quantitation_error', 'curve_range_status',
           'open_analysis', 'write_analysis']
