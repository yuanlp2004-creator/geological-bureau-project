// Generated from FastAPI OpenAPI by app/tools/generate_api_contract.py.

export type AccountUpdateResponse = {
  "id": number
  "updated": boolean
  [key: string]: unknown
}

export type AcquisitionBandSummary = {
  "angle_deg"?: number
  "burn_frame_count": number
  "burn_sha256": string | null
  "ccd_index": number
  "dark_frame_count": number
  "dark_sha256": string | null
  "id": number
  "mean_sha256": string
  "points_count": number
  "storage_mode": "averaged" | "full_interval"
  "turn_index"?: number
  [key: string]: unknown
}

export type AcquisitionDeviceEvent = {
  "ccds": Array<AcquisitionEventCcd>
  "correlation_id"?: string
  "details"?: AcquisitionEventDetails
  "event_type": string
  "frame_count"?: number | null
  "frame_index"?: number | null
  "message"?: string
  "occurred_at"?: string
  "state": string
  [key: string]: unknown
}

export type AcquisitionDisposal = {
  "created_at": string
  "created_by": number | null
  "reason": string
  "sample_id": number
  [key: string]: unknown
}

export type AcquisitionEventCcd = {
  "ccd_index": number
  "compression"?: "zlib"
  "dtype"?: "uint16"
  "endianness"?: "little"
  "peak"?: number
  "peak_position"?: number
  "points"?: Array<number>
  "points_count"?: number
  "points_sha256"?: string
  "raw_byte_length"?: number
  "raw_transfer_sha256"?: string
  [key: string]: unknown
}

export type AcquisitionEventDetails = {
  "sha256"?: string
  [key: string]: unknown
}

export type AcquisitionIntervalResponse = {
  "created_at": string
  "created_by": number | null
  "end_frame_index": number
  "id": number
  "label": string
  "repeat_index": number
  "start_frame_index": number
  "task_id": number
  [key: string]: unknown
}

export type AcquisitionInterventionResponse = {
  "active_capture_id"?: number
  "adapter_session_id": string | null
  "burn_cycle_seconds": number
  "burn_frame_count": number
  "burn_frames_captured": number
  "capture_turn"?: CaptureTurnResponse
  "capture_turns"?: Array<CaptureTurnPageResponse>
  "ccd_indices": Array<number>
  "ccd_layout_id": number
  "completed_at": string | null
  "completed_repeats": number
  "countdown_remaining": number
  "countdown_seconds": number
  "created_at": string
  "created_by": number | null
  "current_repeat_index": number
  "dark_cycle_seconds": number
  "dark_frame_count": number
  "dark_frames_captured": number
  "device_profile_id": number
  "discarded_at": string | null
  "evaporation_condition": Record<string, unknown>
  "excitation_condition": Record<string, unknown>
  "failure_code": string | null
  "failure_message": string | null
  "id": number
  "intervals": Array<AcquisitionIntervalResponse>
  "last_event": AcquisitionDeviceEvent | null
  "last_message": string
  "layout": AcquisitionLayoutResponse
  "messages": Array<AcquisitionMessageResponse>
  "method_id": number | null
  "method_version": number | null
  "method_version_id": number | null
  "monitoring": AcquisitionMonitoringSummary
  "name": string
  "name_length": 10 | 12 | 20
  "naming_mode": "pre_recorded" | "temporary" | "post"
  "paused_from": string | null
  "position_controlled"?: boolean
  "pre_excitation_seconds": number
  "profile": AcquisitionProfileResponse
  "progress": number
  "queue_id": number | null
  "queue_item_id": number | null
  "queue_progress"?: AcquisitionQueueProgress
  "repeat_count": number
  "result_sha256": string | null
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "samples": Array<AcquisitionSampleResponse>
  "sampling_period_seconds": number
  "simulator": Record<string, unknown>
  "started_at": string | null
  "status": "draft" | "countdown" | "pre_excitation" | "burn" | "dark" | "between_repeats" | "paused" | "stopping" | "completed" | "failed" | "stopped"
  "storage_mode": "averaged" | "full_interval"
  "task_kind": "evaporation" | "sample"
  "turns"?: AcquisitionTurns
  "updated_at": string
  [key: string]: unknown
}

export type AcquisitionLayoutResponse = {
  "ccd_indices": Array<number>
  "id": number
  "name": string
  "point_width_um": number
  "points_per_ccd": number
  [key: string]: unknown
}

export type AcquisitionMessageResponse = {
  "code": string
  "created_at": string
  "details": Record<string, unknown>
  "details_json": string
  "id": number
  "level": "info" | "warning" | "error" | "success"
  "message": string
  "task_id": number
  [key: string]: unknown
}

export type AcquisitionMonitoringDecision = {
  "actor_user_id": number | null
  "anomaly_kinds": Array<string>
  "attempt": number
  "correction_offset": number | null
  "created_at": string
  "decision": "accept" | "warn" | "correct" | "retry" | "manual" | "stop"
  "frame_index": number
  "id": number
  "observed": unknown
  "reason": string
  "repeat_index": number
  "task_id": number
  "turn_index": number
  [key: string]: unknown
}

export type AcquisitionMonitoringState = {
  "accept_blocked_reason": string | null
  "accepted_attempts": Record<string, number>
  "attempt": number
  "awaiting_intervention": boolean
  "can_accept": boolean
  "last_anomalies": Array<string>
  "last_summary": string | null
  "retry_count": number
  "status": "pending" | "unmonitored" | "normal" | "alert" | "retrying" | "manual" | "accepted" | "safety_stopped" | "stop_unconfirmed"
  [key: string]: unknown
}

export type AcquisitionMonitoringSummary = {
  "anomaly_policy"?: "warn" | "stop" | "manual"
  "decisions": Array<AcquisitionMonitoringDecision>
  "monitored": boolean
  "retry_limit"?: number
  "search_radius_points"?: number | null
  "state": AcquisitionMonitoringState
  "thresholds"?: Record<string, number> | null
  [key: string]: unknown
}

export type AcquisitionProfileResponse = {
  "id": number
  "mirror": boolean
  "name": string
  "screen_resolution_px": number
  "screen_width_mm": number
  "transport": string
  [key: string]: unknown
}

export type AcquisitionQueueProgress = {
  "completed": number
  "next_item_id": number | null
  "next_sample_name": string | null
  "queue_name": string
  "resume_task_id": number | null
  "task_count": number
  "total": number
  [key: string]: unknown
}

export type AcquisitionSampleResponse = {
  "bands": Array<AcquisitionBandSummary>
  "compensation_notice"?: string
  "completed_at": string | null
  "created_at": string
  "discarded": boolean
  "disposal": AcquisitionDisposal | null
  "failure_code": string | null
  "failure_message": string | null
  "finalized": boolean
  "id": number
  "queue_item_id": number | null
  "repeat_index": number
  "result_sha256": string | null
  "sample_hidden"?: boolean
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "sample_name_original": string
  "sample_order"?: number | null
  "sample_session_id"?: string | null
  "status": "collecting" | "completed" | "failed" | "stopped"
  "storage_mode": "averaged" | "full_interval"
  "task_id": number
  "updated_at": string
  [key: string]: unknown
}

export type AcquisitionTaskResponse = {
  "active_capture_id"?: number
  "adapter_session_id": string | null
  "burn_cycle_seconds": number
  "burn_frame_count": number
  "burn_frames_captured": number
  "capture_turn"?: CaptureTurnResponse
  "capture_turns"?: Array<CaptureTurnPageResponse>
  "ccd_indices": Array<number>
  "ccd_layout_id": number
  "completed_at": string | null
  "completed_repeats": number
  "countdown_remaining": number
  "countdown_seconds": number
  "created_at": string
  "created_by": number | null
  "current_repeat_index": number
  "dark_cycle_seconds": number
  "dark_frame_count": number
  "dark_frames_captured": number
  "device_profile_id": number
  "discarded_at": string | null
  "evaporation_condition": Record<string, unknown>
  "excitation_condition": Record<string, unknown>
  "failure_code": string | null
  "failure_message": string | null
  "id": number
  "intervals": Array<AcquisitionIntervalResponse>
  "last_event": AcquisitionDeviceEvent | null
  "last_message": string
  "layout": AcquisitionLayoutResponse
  "messages": Array<AcquisitionMessageResponse>
  "method_id": number | null
  "method_version": number | null
  "method_version_id": number | null
  "monitoring"?: AcquisitionMonitoringSummary
  "name": string
  "name_length": 10 | 12 | 20
  "naming_mode": "pre_recorded" | "temporary" | "post"
  "paused_from": string | null
  "position_controlled"?: boolean
  "pre_excitation_seconds": number
  "profile": AcquisitionProfileResponse
  "progress": number
  "queue_id": number | null
  "queue_item_id": number | null
  "queue_progress"?: AcquisitionQueueProgress
  "repeat_count": number
  "result_sha256": string | null
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "samples": Array<AcquisitionSampleResponse>
  "sampling_period_seconds": number
  "simulator": Record<string, unknown>
  "started_at": string | null
  "status": "draft" | "countdown" | "pre_excitation" | "burn" | "dark" | "between_repeats" | "paused" | "stopping" | "completed" | "failed" | "stopped"
  "storage_mode": "averaged" | "full_interval"
  "task_kind": "evaporation" | "sample"
  "turns"?: AcquisitionTurns
  "updated_at": string
  [key: string]: unknown
}

export type AcquisitionTurnLine = {
  "actual_wavelength_nm": number
  "ccd_index": number
  "element": string
  "exposure_interval": [number, number] | null
  "id": string
  "point_index": number
  "wavelength_nm": number
  [key: string]: unknown
}

export type AcquisitionTurnPlan = {
  "angle_deg": number
  "ccd_indices": Array<number>
  "end_frame": number
  "geometry": Record<string, unknown>
  "key_band": boolean
  "lines": Array<AcquisitionTurnLine>
  "monitoring": Record<string, unknown>
  "priority": number
  "start_frame": number
  "turn_index": number
  "wavelength_nm": number | null
  [key: string]: unknown
}

export type AcquisitionTurns = {
  "awaiting_turn"?: boolean
  "completed_turns": number
  "multiple": boolean
  "plan": Array<AcquisitionTurnPlan>
  "positioned": boolean
  "turn_index": number
  [key: string]: unknown
}

export type AnalysisCalibrationPosition = {
  "angle_deg"?: number
  "ccd_index": number
  "confirmation_required"?: boolean
  "element": string
  "found": boolean
  "issue"?: string
  "line_id": string
  "line_type": string
  "measured_point": number
  "measured_wavelength_nm": number
  "offset_points"?: number
  "saved_capture_point"?: number
  "source_line_id"?: string
  "stored_point": number
  "stored_wavelength_nm": number
  "theoretical_point": number
  "theoretical_wavelength_nm": number
  "turn_index"?: number
  [key: string]: unknown
}

export type AnalysisCalibrationPreview = {
  "measurement_ready": boolean
  "method_version_id": number
  "positions": Array<AnalysisCalibrationPosition>
  "run_id": number
  "sample_position": number
  "save_allowed": boolean
  "source_key": string
  "spectral_notices"?: Array<string>
  [key: string]: unknown
}

export type AnalysisCalibrationVersion = {
  "conditions": Record<string, unknown>
  "content_sha256": string
  "created_at": string
  "id": number
  "legacy_imported"?: boolean
  "lines"?: Array<MethodStoredLine>
  "state": "draft" | "published"
  "validation_errors": Array<MethodValidationIssue>
  "version": number
  [key: string]: unknown
}

export type AnalysisCandidate = {
  "background": number
  "calculation_profile": "legacy_2_0_2" | "modern_v1"
  "ccd_index": number
  "corrected_expected_position": number
  "element": string
  "expected_position": number
  "gaussian_area": number | null
  "gaussian_center": number | null
  "gaussian_peak_height": number | null
  "gaussian_sigma": number | null
  "intermediates": Record<string, unknown>
  "line_id": string
  "line_position": number
  "line_type": string
  "net_signal": number
  "peak_height": number
  "peak_position": number
  "quantitative_signal": number
  "sample_position": number
  "spectrum_window": Array<AnalysisWindowPoint>
  "wavelength_nm": number
  "window_end": number
  "window_start": number
  [key: string]: unknown
}

export type AnalysisCapturePosition = {
  "ccd_index": number
  "point_index": number
  "turn_index": number
  [key: string]: unknown
}

export type AnalysisCheckpoint = {
  "accepted_position": number | null
  "automatic_position": number
  "candidate": AnalysisCandidate
  "deadline_at": string
  "id": number
  "line_id": string
  "line_position": number
  "resolved_at": string | null
  "run_id": number
  "sample_position": number
  "sequence": number
  "spectrum_window": Array<AnalysisWindowPoint>
  "status": "pending" | "accepted" | "discarded" | "cancelled"
  "window_end": number
  "window_start": number
  [key: string]: unknown
}

export type AnalysisControlAdaptation = {
  "adjustment_set_id": number
  "created_at": string
  "id": number
  "line_id": string
  "qc_snapshot_id": number
  "run_id": number
  "snapshot": AnalysisControlValues
  "snapshot_json": string
  "snapshot_sha256": string
  [key: string]: unknown
}

export type AnalysisControlValues = {
  "factor": number
  "sample_name": string
  "target_value": number
  "verified_value"?: number
  [key: string]: unknown
}

export type AnalysisCurveActionResult = {
  "action": "set_fit" | "set_coordinate" | "set_active" | "adjust" | "restore" | "restore_all"
  "actor_user_id": number | null
  "after": Record<string, unknown>
  "before": Record<string, unknown>
  "created_at": string
  "id": number
  "line_id": string
  "point_index": number | null
  "qc_snapshot_id": number
  "reason": string
  "run_id": number
  [key: string]: unknown
}

export type AnalysisCurveChartPoint = {
  "intensity": number
  "value": number
  [key: string]: unknown
}

export type AnalysisCurveDiagnosticPoint = {
  "active": boolean
  "adjusted_intensity": number | null
  "calculated_value": number
  "name": string
  "original_active": boolean
  "original_intensity": number | null
  "point_index": number
  "qc_group": AnalysisCurveQcGroup | null
  "relative_error_percent": number | null
  "residual": number
  "standard_value": number
  [key: string]: unknown
}

export type AnalysisCurveDiagnostics = {
  "correlation"?: number | null
  "maximum_absolute_error"?: number
  "points"?: Array<AnalysisCurveDiagnosticPoint>
  "rmse"?: number
  "sample_preview"?: Array<AnalysisCurveSamplePreview>
  [key: string]: unknown
}

export type AnalysisCurveLine = {
  "active_curve_snapshot_id": number | null
  "can_restore_method"?: boolean
  "control_adaptations": Array<AnalysisControlAdaptation>
  "decimal_places": number
  "element": string
  "line_id": string
  "reference_samples"?: Array<AnalysisReferenceSample>
  "snapshots": Array<AnalysisCurveSnapshot>
  "unit": string
  "wavelength_nm": number
  "workspace": AnalysisCurveWorkspace
  [key: string]: unknown
}

export type AnalysisCurvePoint = {
  "active": boolean
  "adjusted_intensity": number | null
  "name": string
  "original_active": boolean
  "original_intensity": number | null
  "point_index": number
  "qc_group": AnalysisCurveQcGroup | null
  "standard_value": number
  [key: string]: unknown
}

export type AnalysisCurvePrintJob = {
  "actor_user_id": number | null
  "byte_length": number
  "content_sha256": string
  "created_at": string
  "curve_snapshot_id": number
  "id": number
  "mode": "image" | "text"
  "request": Record<string, unknown>
  "run_id": number
  [key: string]: unknown
}

export type AnalysisCurveQcGroup = {
  "acquisition_task_id": number
  "effective_count": number
  [key: string]: unknown
}

export type AnalysisCurveResult = {
  "acquisition_task_id": number
  "calculated_value": number
  "content_status"?: "below" | "within" | "above" | null
  "created_at": string
  "curve_snapshot_id": number
  "effective_count": number
  "id": number
  "intensity": number
  "is_standard": boolean
  "range_label"?: string
  "range_limited"?: boolean
  "range_max"?: number
  "range_min"?: number
  "range_status"?: "below" | "within" | "above"
  "result_sha256": string
  "run_id": number
  "sample_group_position": number | null
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "standard_value": number | null
  [key: string]: unknown
}

export type AnalysisCurveSamplePreview = {
  "calculated_value": number | null
  "content_status"?: "below" | "within" | "above" | null
  "intensity": number | null
  "management_sample": boolean
  "peak_fallback"?: string
  "range_label"?: string
  "range_limited"?: boolean
  "range_max"?: number
  "range_min"?: number
  "range_status"?: "below" | "within" | "above"
  "sample_name": string
  [key: string]: unknown
}

export type AnalysisCurveSnapshot = {
  "adjustment_set_id": number
  "chart": Array<AnalysisCurveChartPoint>
  "coordinate_type": "normal" | "logarithmic"
  "created_at": string
  "created_by": number | null
  "diagnostics": AnalysisCurveDiagnostics
  "fit": Record<string, unknown>
  "fit_mode": "linear" | "quadratic" | "cubic" | "spline"
  "id": number
  "line_id": string
  "points": Array<AnalysisCurvePoint>
  "publishable": boolean
  "qc_current"?: boolean | null
  "qc_snapshot_id": number
  "result_sha256": string
  "run_id": number
  "sequence": number
  [key: string]: unknown
}

export type AnalysisCurveWorkspace = {
  "adjustment_set_id": number | null
  "coordinate_type": "normal" | "logarithmic"
  "fit_mode": "linear" | "quadratic" | "cubic" | "spline"
  "points": Array<AnalysisCurvePoint>
  "sequence": number
  [key: string]: unknown
}

export type AnalysisCurves = {
  "actions": Array<AnalysisCurveActionResult>
  "lines": Array<AnalysisCurveLine>
  "merges": Array<AnalysisResultMerge>
  "print_jobs": Array<AnalysisCurvePrintJob>
  "results": Array<AnalysisCurveResult>
  [key: string]: unknown
}

export type AnalysisFileEntry = {
  "name": string
  "repeats": number
  [key: string]: unknown
}

export type AnalysisInputSnapshot = {
  "method_content_sha256"?: string
  "method_version_id"?: number
  "profile"?: "legacy_2_0_2" | "modern_v1"
  "sample_numbering"?: AnalysisNumbering
  "samples"?: Array<AnalysisSnapshotSample | number>
  [key: string]: unknown
}

export type AnalysisIntensityDefaultsResponse = {
  "print_intensity": boolean
  "print_to_text": boolean
  "save_intensity": boolean
  "save_positions": boolean
  [key: string]: unknown
}

export type AnalysisInterventionResult = {
  "action": "accept" | "discard"
  "actor_user_id": number | null
  "after_position": number
  "before_position": number
  "checkpoint_id": number
  "created_at": string
  "id": number
  "reason": string
  "run_id": number
  [key: string]: unknown
}

export type AnalysisLegacyImportResponse = {
  "sample_ids": Array<number>
  [key: string]: unknown
}

export type AnalysisLegacyReference = {
  "coefficients": [number, number, number]
  "gap_points": Array<number>
  "line_id": string
  "offset_points": number
  "points_per_ccd": number
  "theoretical_point": number
  [key: string]: unknown
}

export type AnalysisLegacySource = {
  "band_id": number | null
  "band_name": string
  "format": "cdt" | "cmt"
  "id": number
  "measure_time": string | null
  "record_index": number
  "sample_name": string
  "sample_no": number | null
  "source_filename": string | null
  "source_sha256": string
  [key: string]: unknown
}

export type AnalysisLineResult = {
  "background": number
  "calculation_profile": "legacy_2_0_2" | "modern_v1"
  "ccd_index": number
  "created_at": string
  "element": string
  "expected_position": number
  "gaussian_area": number | null
  "gaussian_center": number | null
  "gaussian_peak_height": number | null
  "gaussian_sigma": number | null
  "id": number
  "intermediates": Record<string, unknown>
  "intervention_id": number | null
  "line_id": string
  "line_position": number
  "line_type": string
  "net_signal": number
  "peak_height": number
  "peak_position": number
  "quantitative_signal": number
  "result_sha256": string
  "run_id": number
  "sample_position": number
  "wavelength_nm": number
  [key: string]: unknown
}

export type AnalysisMatrixResult = {
  "calculation_profile": "legacy_2_0_2" | "modern_v1"
  "element": string
  "line_id": string
  "quantitative_signal": number
  "wavelength_nm": number
  [key: string]: unknown
}

export type AnalysisMergedSample = {
  "acquisition_task_id": number
  "sample_group_position"?: number
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "values": Array<AnalysisMergedValue>
  [key: string]: unknown
}

export type AnalysisMergedValue = {
  "candidate_count": number
  "content_status"?: "below" | "within" | "above" | null
  "curve_snapshot_id": number
  "element": string
  "intensity": number
  "line_id": string
  "peak_fallback"?: string
  "range_label"?: string
  "range_limited"?: boolean
  "range_max"?: number
  "range_min"?: number
  "range_status"?: "below" | "within" | "above"
  "value": number
  [key: string]: unknown
}

export type AnalysisMessage = {
  "code": string
  "created_at": string
  "details": Record<string, unknown>
  "id": number
  "level": "info" | "warning" | "error" | "success"
  "message": string
  "run_id": number
  [key: string]: unknown
}

export type AnalysisMethodOption = {
  "calculation_profile": "legacy_2_0_2" | "modern_v1"
  "method_id": number
  "method_version_id": number
  "name": string
  "repeat_defaults": AnalysisRepeatDefaults
  "version": number
  [key: string]: unknown
}

export type AnalysisNumberFileResponse = {
  "entries": Array<AnalysisFileEntry>
  [key: string]: unknown
}

export type AnalysisNumbering = {
  "entries": Array<AnalysisSampleNumber>
  "source_sample_ids": Array<number>
  [key: string]: unknown
}

export type AnalysisOptionsResponse = {
  "intensity_output_defaults": AnalysisIntensityDefaultsResponse
  "legacy_sources": Array<AnalysisLegacySource>
  "method_versions": Array<AnalysisMethodOption>
  "preferences": AnalysisPreferencesResponse
  "profiles": Array<"legacy_2_0_2" | "modern_v1">
  "samples": Array<AnalysisSampleOption>
  [key: string]: unknown
}

export type AnalysisPreferencesResponse = {
  "cmt_band_mean": boolean
  "dark_round_time_seconds": number
  "dispersion_allow_gap_error_um": number
  "dispersion_nominal_gap_um": number
  "log_analysis": boolean
  "look_band": boolean
  "wait_time_ms": number
  [key: string]: unknown
}

export type AnalysisQcDecisionResult = {
  "acquisition_task_id": number
  "action": "accept" | "exclude" | "restore"
  "actor_user_id": number | null
  "after_included": 0 | 1 | null
  "before_included": 0 | 1 | null
  "created_at": string
  "id": number
  "line_id": string
  "line_result_id": number | null
  "reason": string
  "run_id": number
  "sample_group_position": number | null
  [key: string]: unknown
}

export type AnalysisQcGroup = {
  "acquisition_task_id": number
  "element": string
  "line_id": string
  "management_sample"?: boolean
  "members": Array<AnalysisQcMember>
  "repeat_count": number
  "sample_group_position"?: number
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "standard_index": number | null
  "statistics": AnalysisQcStatistics
  "warning_accepted": boolean
  "warnings": Array<AnalysisQcWarning>
  "wavelength_nm": number
  [key: string]: unknown
}

export type AnalysisQcHistory = {
  "created_at": string
  "id": number
  "publishable": boolean
  "result_sha256": string
  "sequence": number
  [key: string]: unknown
}

export type AnalysisQcMember = {
  "included": boolean
  "invalid_internal_standard"?: boolean
  "invalid_peak"?: boolean
  "last_decision_id": number | null
  "line_result_id": number
  "peak_confirmed"?: boolean
  "peak_fallback"?: string
  "repeat_index": number
  "sample_position": number
  "saturated"?: boolean
  "source_sha256": string
  "value": number
  [key: string]: unknown
}

export type AnalysisQcSnapshot = {
  "created_at": string
  "created_by": number | null
  "groups": Array<AnalysisQcGroup>
  "id": number
  "publishable": boolean
  "result_sha256": string
  "run_id": number
  "sequence": number
  [key: string]: unknown
}

export type AnalysisQcStatistics = {
  "effective_count": number
  "id": number | null
  "maximum": number | null
  "mean": number | null
  "minimum": number | null
  "range": number | null
  "rsd": number | null
  "stddev": number | null
  [key: string]: unknown
}

export type AnalysisQcWarning = {
  "actual"?: number
  "code": string
  "message": string
  "threshold"?: number
  [key: string]: unknown
}

export type AnalysisQuality = {
  "decisions": Array<AnalysisQcDecisionResult>
  "latest_snapshot": AnalysisQcSnapshot | null
  "snapshot_history": Array<AnalysisQcHistory>
  [key: string]: unknown
}

export type AnalysisReferenceSample = {
  "acquisition_task_id": number
  "calculated_value": number | null
  "content_status"?: "below" | "within" | "above" | null
  "eligible": boolean
  "intensity": number | null
  "management_sample": boolean
  "peak_fallback"?: string
  "range_label"?: string
  "range_limited"?: boolean
  "range_max"?: number
  "range_min"?: number
  "range_status"?: "below" | "within" | "above"
  "reference_value": number | null
  "sample_group_position": number | null
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  [key: string]: unknown
}

export type AnalysisRepeatDefaults = {
  "control_repeats": number
  "sample_repeats": number
  "standard_repeats": number
  [key: string]: unknown
}

export type AnalysisReportRow = {
  "analysis_run_id": number
  "calculated_value": number
  "calculation_profile": string
  "curve_snapshot_id": number
  "display_value"?: string
  "element": string
  "line_id": string
  "merge_snapshot_id": number
  "qc_snapshot_id"?: number
  "qc_status": string
  "report_number": string
  "sample_display_name"?: string
  "sample_name": string
  "sample_number_history"?: Array<ReportSampleHistory>
  "unit": string
  "wavelength_nm": number
  [key: string]: unknown
}

export type AnalysisResultMerge = {
  "created_at": string
  "created_by": number | null
  "curve_snapshot_ids": Array<number>
  "id": number
  "result_sha256": string
  "results": Array<AnalysisMergedSample>
  "run_id": number
  "sequence": number
  [key: string]: unknown
}

export type AnalysisRunResponse = {
  "calculation_profile": "legacy_2_0_2" | "modern_v1"
  "checkpoint": AnalysisCheckpoint | null
  "completed_at": string | null
  "created_at": string
  "created_by": number | null
  "current_line_position": number
  "current_sample_position": number
  "curves": AnalysisCurves
  "failure_code": string | null
  "failure_details": Record<string, unknown>
  "failure_message": string | null
  "id": number
  "input_sha256": string
  "input_snapshot": AnalysisInputSnapshot
  "intervention_timeout_seconds": number
  "interventions": Array<AnalysisInterventionResult>
  "line_results": Array<AnalysisLineResult>
  "measurement_calibration"?: MeasurementCalibrationResponse
  "messages": Array<AnalysisMessage>
  "method_id": number
  "method_name": string
  "method_version": number
  "method_version_id": number
  "name": string
  "quality": AnalysisQuality
  "result_sha256": string | null
  "sample_sources"?: Array<AnalysisSampleSource>
  "samples": Array<AnalysisRunSample>
  "slow_mode": boolean
  "started_at": string | null
  "status": "draft" | "running" | "paused" | "completed" | "cancelled" | "failed"
  "updated_at": string
  [key: string]: unknown
}

export type AnalysisRunSample = {
  "acquisition_sample_id": number
  "compensation_notice"?: string
  "completed_at": string | null
  "id": number
  "input_sha256": string
  "position": number
  "result_matrix": Array<AnalysisMatrixResult>
  "result_sha256": string | null
  "run_id": number
  "sample_name": string
  [key: string]: unknown
}

export type AnalysisRunSummary = {
  "id": number
  "name": string
  "status": "draft" | "running" | "paused" | "completed" | "cancelled" | "failed"
  [key: string]: unknown
}

export type AnalysisSampleNumber = {
  "name": string
  "repeats": number
}

export type AnalysisSampleOption = {
  "acquisition_task_id": number
  "acquisition_task_name": string
  "compensation_notice"?: string
  "completed_at"?: string | null
  "id": number
  "input_sha256": string | null
  "method_id": number | null
  "method_version": number | null
  "method_version_id": number
  "number_group"?: string | null
  "number_position"?: number | null
  "repeat_index": number
  "sample_hidden"?: boolean
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "sample_name_original"?: string | null
  "sample_order"?: number | null
  "sample_session_id"?: string | null
  [key: string]: unknown
}

export type AnalysisSampleSource = {
  "id": number
  "management_sample": boolean
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "task_id": number
  [key: string]: unknown
}

export type AnalysisSavedCalibration = {
  "changed_line_id"?: string | null
  "created_at": string
  "current_version": number | null
  "description": string
  "id": number
  "is_current"?: boolean
  "latest_version": number
  "name": string
  "published_version": AnalysisCalibrationVersion | null
  "status": "active" | "paused" | "deleted"
  "updated_at": string
  "version": AnalysisCalibrationVersion
  "work_type": string
  [key: string]: unknown
}

export type AnalysisSnapshotSample = {
  "acquisition_task_id"?: number
  "bands"?: Array<AcquisitionBandSummary>
  "capture_name"?: string
  "id": number
  "name"?: string
  "number_group"?: string
  "number_position"?: number
  "numbered_kind"?: "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "numbered_repeat_index"?: number
  "result_sha256"?: string | null
  "sample_group_position"?: number
  "sample_name_original"?: string | null
  "saved_line_positions"?: Record<string, AnalysisCapturePosition>
  [key: string]: unknown
}

export type AnalysisSpectrumBand = {
  "angle_deg"?: number
  "ccd_index": number
  "mean_points": Array<number>
  "mean_sha256": string
  "observation_frame_count": number
  "source_mean_sha256"?: string
  "turn_index"?: number
  "wavelengths_nm"?: Array<number | null>
  [key: string]: unknown
}

export type AnalysisSpectrumLine = {
  "angle_deg"?: number
  "ccd_index": number
  "element": string
  "exposure_interval": [number, number] | null
  "id": string
  "line_type"?: string | null
  "point": number
  "source_line_id"?: string | null
  "turn_index"?: number
  "wavelength_nm": number
  [key: string]: unknown
}

export type AnalysisSpectrumResponse = {
  "acquisition_sample_id": number
  "bands": Array<AnalysisSpectrumBand>
  "compensation_notice"?: string
  "exposure_interval": [number, number] | null
  "legacy_reference"?: AnalysisLegacyReference
  "lines": Array<AnalysisSpectrumLine>
  "run_id": number
  "sample_name": string
  "sample_position": number
  "selected_line_id": string | null
  [key: string]: unknown
}

export type AnalysisWindowPoint = {
  "point_index": number
  "value": number
  [key: string]: unknown
}

export type AuthIdentity = {
  "id": number
  "permissions": Array<string>
  "roles": Array<string>
  "username": string
  [key: string]: unknown
}

export type AuthSessionResponse = {
  "access_token": string
  "desktop_ticket"?: string
  "expires_at": string | null
  "token_type": "bearer"
  "user": AuthIdentity
  [key: string]: unknown
}

export type AuthStatusResponse = {
  "bootstrapped": boolean
  [key: string]: unknown
}

export type BootstrapResponse = {
  "created": boolean
  "username": string
  [key: string]: unknown
}

export type CaptureTurnPageResponse = {
  "angle_deg": number
  "id": number
  "status": "draft" | "countdown" | "pre_excitation" | "burn" | "dark" | "between_repeats" | "paused" | "stopping" | "completed" | "failed" | "stopped"
  "turn_index": number
  [key: string]: unknown
}

export type CaptureTurnResponse = {
  "angle_deg": number
  "group"?: string
  "multiple": boolean
  "turn_index": number
  [key: string]: unknown
}

export type CompletedSampleConcentrations = {
  "calculation_profile": "legacy_2_0_2" | "modern_v1"
  "method_name": string
  "method_notice"?: string
  "method_version": number
  "method_version_id": number
  "record_id": string
  "repeat_index": number
  "rows": Array<SpectrumConcentrationRow>
  "sample_id": number
  "sample_name": string
  "status": "available" | "partial" | "unavailable"
  "task_id": number
  [key: string]: unknown
}

export type CoordinateTypeOption = {
  "label": string
  "value": "normal" | "logarithmic"
  [key: string]: unknown
}

export type CreatedRoleResponse = {
  "id": number
  "name": string
  "permission_keys": Array<string>
  [key: string]: unknown
}

export type CreatedUserResponse = {
  "enabled": boolean
  "id": number
  "role_ids": Array<number>
  "username": string
  [key: string]: unknown
}

export type CurrentUserResponse = {
  "expires_at": string | null
  "id": number
  "permissions": Array<string>
  "roles": Array<string>
  "username": string
  [key: string]: unknown
}

export type DispersionBindingResponse = {
  "calibration_version_id": number
  "created_at": string
  "created_by": number | null
  "id": number
  "method_id": number
  "method_version": number
  "method_version_id": number
  [key: string]: unknown
}

export type DispersionBindingSummary = {
  "calibration_name": string
  "calibration_state": "draft" | "published" | "superseded"
  "calibration_version": number
  "calibration_version_id": number
  "created_at": string
  "created_by": number | null
  "id": number
  "method_id": number
  "method_version": number
  "method_version_id": number
  [key: string]: unknown
}

export type DispersionCalibrationResponse = {
  "archived"?: boolean
  "calibration_id": number | null
  "ccd_layout_id": number
  "coefficients": Array<number>
  "created_at": string
  "display_name"?: string
  "id": number
  "inputs_current"?: boolean
  "legacy_results"?: DispersionLegacyResults | null
  "name": string
  "point_count": number
  "publishable": boolean
  "residual_limit_points": number
  "residual_max": number
  "residual_rms": number
  "residuals": Array<DispersionResidual>
  "source_task_id": number | null
  "state": "draft" | "published" | "superseded"
  "version": number
  "wavelength_max": number
  "wavelength_min": number
  [key: string]: unknown
}

export type DispersionCoordinateResponse = {
  "ccd_index": number
  "point_index": number
  [key: string]: unknown
}

export type DispersionDefaultsResponse = {
  "dark_frame_count": number
  "frame_count": number
  "pre_excitation_seconds": number
  "sampling_period_seconds": number
  [key: string]: unknown
}

export type DispersionEvent = {
  "ccds": Array<AcquisitionEventCcd>
  "correlation_id"?: string
  "details"?: DispersionEventDetails
  "event_type"?: string
  "frame_count"?: number | null
  "frame_index"?: number | null
  "message"?: string
  "occurred_at"?: string
  "state"?: string
  [key: string]: unknown
}

export type DispersionEventDetails = {
  "byte_length"?: number
  "ccd_indices"?: Array<number>
  "frame_size"?: number
  "headers"?: Array<number>
  "mirror"?: boolean
  "seed"?: number
  "sha256"?: string
  "simulated_points_sha256"?: string
  [key: string]: unknown
}

export type DispersionFrameResponse = {
  "byte_length": number
  "captured_at": string
  "ccd_index": number
  "frame_index": number
  "headers": Array<number> | DispersionSourceHeader
  "id": number
  "phase": "burn" | "dark"
  "points": Array<number>
  "points_count": number
  "points_sha256": string
  "sha256": string
  "task_id": number
  "virtual_time_ms": number
  [key: string]: unknown
}

export type DispersionFrameSummary = {
  "frame_count": number
  "last_frame_index": number
  "phase": "burn" | "dark"
  [key: string]: unknown
}

export type DispersionLayoutOption = {
  "ccd_indices": Array<number>
  "ccds_per_frame": number
  "frame_count": number
  "id": number
  "name": string
  "point_width_um": number
  "points_per_ccd": number
  "wavelength_max": number
  "wavelength_min": number
  [key: string]: unknown
}

export type DispersionLegacyLine = {
  "ccd_index": number
  "line_id": number
  "measured_step": number | null
  "point_index": number | null
  [key: string]: unknown
}

export type DispersionLegacyResults = {
  "intercept": number
  "linear_coefficient": number
  "maximum_error": number
  "quadratic_coefficient": number
  "rows": Array<DispersionStepError>
  "step_range": [number, number]
  "wave_per_step": number | null
  "wavelength_range": [number, number]
  [key: string]: unknown
}

export type DispersionLegacySource = {
  "band_id": number | null
  "band_name": string
  "format": "wdt"
  "id": number
  "measure_time": string | null
  "record_index": number
  "sample_name": string
  "sample_no": number | null
  "source_filename": string | null
  "source_sha256": string
  [key: string]: unknown
}

export type DispersionLineDeletion = {
  "deleted": boolean
  "id": number
  [key: string]: unknown
}

export type DispersionLineResponse = {
  "adjustment_points": number
  "ccd_index": number
  "created_at": string
  "element": string
  "expected_position": number | null
  "id": number
  "located_position": number | null
  "position_frame_id": number | null
  "position_source": string | null
  "position_state": "pending" | "located" | "saved"
  "saved_position": number | null
  "task_id": number
  "updated_at": string
  "wavelength_nm": number
  [key: string]: unknown
}

export type DispersionLocationError = {
  "code": string
  "details": Record<string, unknown>
  "line_id": number
  "message": string
  [key: string]: unknown
}

export type DispersionLocationsResponse = {
  "all_succeeded": boolean
  "errors": Array<DispersionLocationError>
  "located": Array<DispersionLineResponse>
  "task_id": number
  [key: string]: unknown
}

export type DispersionManagementResponse = {
  "action": "delete" | "rename" | "archive" | "restore"
  "id": number
  [key: string]: unknown
}

export type DispersionObservationResponse = {
  "ccd": number
  "exposure": [number, number]
  "frame_sha256": Array<string>
  "label": string
  "point_width_um": number
  "points": Array<number>
  "task_id": number
  [key: string]: unknown
}

export type DispersionOptionsResponse = {
  "calibration_versions": Array<DispersionCalibrationResponse>
  "ccd_layouts": Array<DispersionLayoutOption>
  "device_profiles": Array<DispersionProfileOption>
  "gap_limits_um": [number, number]
  "legacy_sources": Array<DispersionLegacySource>
  "preliminary_defaults": DispersionDefaultsResponse
  "states": Array<"draft" | "pre_excitation" | "burn" | "dark" | "paused" | "stopping" | "completed" | "failed" | "stopped">
  [key: string]: unknown
}

export type DispersionProfile = {
  "id": number
  "name": string
  "screen_resolution_px"?: number
  "screen_width_mm"?: number
  "transport": string
  [key: string]: unknown
}

export type DispersionProfileOption = {
  "ccd_indices": Array<number>
  "ccds_per_frame": number
  "frame_count": number
  "id": number
  "name": string
  "points_per_ccd": number
  "screen_resolution_px"?: number
  "screen_width_mm"?: number
  "transport": string
  [key: string]: unknown
}

export type DispersionResidual = {
  "ccd_index": number
  "element": string
  "line_id": number
  "measured_position": number
  "predicted_position": number
  "residual_points": number
  "wavelength_nm": number
  [key: string]: unknown
}

export type DispersionSourceHeader = {
  "source_frame_index"?: number
  "source_record_id"?: number
  [key: string]: unknown
}

export type DispersionStepError = {
  "ccd_index": number
  "element": string
  "line_id": number
  "measured_position": number
  "predicted_position": number
  "residual_points": number
  "step_error": number
  "wavelength_nm": number
  [key: string]: unknown
}

export type DispersionTaskLayout = {
  "ccd_indices": Array<number>
  "ccds_per_frame": number
  "frame_count": number
  "gap_points": Array<number>
  "id": number
  "name": string
  "point_width_um": number
  "points_per_ccd": number
  [key: string]: unknown
}

export type DispersionTaskResponse = {
  "active_capture_id"?: number
  "adapter_session_id": string | null
  "burn_frames_captured": number
  "calibrations": Array<DispersionCalibrationResponse>
  "capture_turn"?: CaptureTurnResponse
  "capture_turns"?: Array<DispersionTurnPage>
  "ccd_indices": Array<number>
  "ccd_layout_id": number
  "condition": Record<string, unknown>
  "created_at": string
  "dark_frame_count": number
  "dark_frames_captured": number
  "device_profile_id": number
  "failure_code": string | null
  "failure_message": string | null
  "frame_count": number
  "frame_summary": Array<DispersionFrameSummary>
  "id": number
  "last_event": DispersionEvent | null
  "last_frame_index": number | null
  "layout": DispersionTaskLayout
  "legacy_lines"?: Array<DispersionLegacyLine>
  "lines": Array<DispersionLineResponse>
  "method_id": number | null
  "method_version": number | null
  "name": string
  "paused_from": string | null
  "position_controlled"?: boolean
  "positioning"?: boolean
  "pre_excitation_seconds": number
  "profile": DispersionProfile
  "residual_limit_points": number
  "sampling_period_seconds": number
  "status": "draft" | "pre_excitation" | "burn" | "dark" | "paused" | "stopping" | "completed" | "failed" | "stopped"
  "stop_confirmed"?: boolean
  "updated_at": string
  [key: string]: unknown
}

export type DispersionTurnPage = {
  "angle_deg": number
  "id": number
  "status": "draft" | "pre_excitation" | "burn" | "dark" | "paused" | "stopping" | "completed" | "failed" | "stopped"
  "turn_index": number
  [key: string]: unknown
}

export type FitModeOption = {
  "label": string
  "value": "linear" | "quadratic" | "cubic" | "spline"
  [key: string]: unknown
}

export type FrozenDatSource = {
  "id": number
  "matrix_sha256": string
  "source_sha256": string
  [key: string]: unknown
}

export type FullTimeIgnition = {
  "burn_count"?: number
  "burn_cyc"?: number | null
  "dark_count"?: number
  "dark_cyc"?: number | null
  "pre_burn"?: number | null
  "present"?: boolean
  "source_table"?: string | null
  [key: string]: unknown
}

export type ImportedSampleQueueResponse = {
  "created_at": string
  "created_by": number | null
  "expanded_bands": number
  "id": number
  "items": Array<SampleQueueItemResponse>
  "name": string
  "name_length": 10 | 12 | 20
  "record_count": number
  "source_sha256": string
  "status": "draft" | "ready" | "completed"
  "updated_at": string
  [key: string]: unknown
}

export type InternalStandardModeOption = {
  "label": string
  "value": "none" | "background" | "line"
  [key: string]: unknown
}

export type IntervalFrame = {
  "adc": Array<number>
  "frame_index": number
  "sha256": string
  [key: string]: unknown
}

export type IntervalMean = {
  "sha256": string
  "values": Array<number>
  [key: string]: unknown
}

export type LegacyDatReportRow = {
  "calculated_value": number
  "calculation_profile": string
  "curve_snapshot_id": null
  "display_value"?: string
  "element": string
  "legacy_result_id": number
  "qc_status": string
  "report_number": string
  "sample_display_name"?: string
  "sample_index": number
  "sample_name": string
  "source_sha256": string
  "unit": string
  "wavelength_nm": null
  [key: string]: unknown
}

export type LegacyMethodTimestamp = {
  "value"?: string
  [key: string]: unknown
}

export type LineDetectabilityResponse = {
  "angle_deg"?: unknown
  "angle_slot"?: number | null
  "ccd_index"?: number
  "ccd_label"?: string
  "detectable": boolean
  "frame_index"?: number
  "message": string
  "point_index"?: number
  "reason_code": string
  [key: string]: unknown
}

export type ListedRoleResponse = {
  "built_in": boolean
  "description": string
  "id": number
  "name": string
  "permission_keys": Array<string>
  [key: string]: unknown
}

export type ListedUserResponse = {
  "built_in"?: boolean
  "created_at": string
  "enabled": 0 | 1
  "id": number
  "role_ids": Array<number>
  "roles": Array<string>
  "updated_at": string
  "username": string
  [key: string]: unknown
}

export type MeasurementAnchor = {
  "ccd_index": number
  "measured_point": number
  "saved_capture_points"?: Record<string, number>
  "turn_index"?: number
  [key: string]: unknown
}

export type MeasurementCalibrationResponse = {
  "allow_ccd_drift_um": number
  "lines_search_points"?: Record<string, number> | null
  "lines_source_key": string
  "manual_points"?: Record<string, number> | null
  "passes"?: number
  "positions": Record<string, MeasurementAnchor>
  "reference_search_points"?: Record<string, number> | null
  "reference_source_key": string
  "sample_position": number
}

export type MethodCcdRange = {
  "ccd_index": number
  "safe_end_nm": number
  "safe_start_nm": number
  "wavelength_end_nm": number
  "wavelength_start_nm": number
  [key: string]: unknown
}

export type MethodCurrentResponse = {
  "action_state": string
  "actions": Record<string, boolean>
  "method": MethodResponse | null
  "method_id": number | null
  "referenced_version": MethodVersion | null
  "status": "active" | "paused" | "deleted" | null
  "title": string | null
  "version": number | null
  "work_type": string | null
  [key: string]: unknown
}

export type MethodDeletionResponse = {
  "deleted": boolean
  "id": number
  [key: string]: unknown
}

export type MethodDetectedLine = {
  "coordinate_type"?: "normal" | "logarithmic"
  "critical_band"?: boolean
  "detectability": LineDetectabilityResponse
  "element"?: string
  "enabled"?: boolean
  "exposure_end_frame"?: number | null
  "exposure_start_frame"?: number | null
  "fit_mode"?: "linear" | "quadratic" | "cubic" | "spline"
  "id"?: string
  "internal_standard_mode"?: "none" | "background" | "line"
  "line_type"?: "baseline" | "analysis" | "internal_standard" | "positioning"
  "order": number
  "peak_mode"?: "max_single_point" | "gaussian"
  "priority"?: number
  "reference_baseline": boolean
  [key: string]: unknown
}

export type MethodDispersionOption = {
  "ccd_layout_id": number
  "ccd_ranges": Array<MethodCcdRange>
  "enabled": boolean
  "id": number
  "name": string
  "wavelength_max": number
  "wavelength_min": number
  [key: string]: unknown
}

export type MethodLayoutOption = {
  "allow_drift_um": number
  "ccd_indices": Array<number>
  "ccd_labels": Array<string>
  "ccds_per_frame": number
  "frame_count": number
  "id": number
  "name": string
  "point_width_um": number
  "points_per_ccd": number
  [key: string]: unknown
}

export type MethodLineCollectionResponse = {
  "exposure_mode": "simple_mean" | "line_interval"
  "frame_count": unknown
  "lines": Array<MethodDetectedLine>
  "method_id": number
  "state": "draft" | "published"
  "version": number
  [key: string]: unknown
}

export type MethodOffsetResponse = {
  "ccd_index": number
  "point_delta": number
  "reference_point_index"?: number | null
  "wavelength_delta_nm": number
  [key: string]: unknown
}

export type MethodOptionsResponse = {
  "ccd_layouts": Array<MethodLayoutOption>
  "dark_round_time_seconds": number
  "dispersion_calibrations": Array<MethodDispersionOption>
  "limits": Record<string, Array<number> | number>
  "storage_modes": Array<MethodStorageMode>
  [key: string]: unknown
}

export type MethodResponse = {
  "changed_line_id": string | null
  "created_at": string
  "current_version": number | null
  "description": string
  "id": number
  "is_current": boolean
  "latest_version": number | null
  "name": string
  "published_version": MethodVersion | null
  "status": "active" | "paused" | "deleted"
  "updated_at": string
  "version": MethodVersion | null
  "work_type": string
  [key: string]: unknown
}

export type MethodStorageMode = {
  "label": string
  "value": "averaged" | "full_interval"
  [key: string]: unknown
}

export type MethodStoredLine = {
  "order": number
  "reference_baseline": boolean
  [key: string]: unknown
}

export type MethodValidationIssue = {
  "code": string
  "field": string
  "message": string
  [key: string]: unknown
}

export type MethodVersion = {
  "conditions": Record<string, unknown>
  "content_sha256": string
  "created_at": string
  "id": number
  "legacy_imported": boolean
  "lines": Array<MethodStoredLine>
  "state": "draft" | "published"
  "validation_errors": Array<MethodValidationIssue>
  "version": number
  [key: string]: unknown
}

export type PeakModeOption = {
  "label": string
  "value": "max_single_point" | "gaussian"
  [key: string]: unknown
}

export type PostProcessingConversion = {
  "id": string
  "input_sha256": string
  "report": Record<string, unknown>
  "sample_ids": Array<number>
  "source_hashes": Array<string>
  "source_record_ids": Array<string>
  "status": "converted" | "failed"
  "task_ids": Array<number>
  [key: string]: unknown
}

export type PostProcessingConversions = {
  "runs": Array<PostProcessingConversion>
  [key: string]: unknown
}

export type PostProcessingExport = {
  "byte_length": number
  "content_sha256": string
  "id": string
  "input_sha256": string
  "path": string
  "report": Record<string, unknown>
  "status": "completed"
  [key: string]: unknown
}

export type PostProcessingExportHistory = {
  "byte_length": number
  "content_sha256": string | null
  "id": string
  "input_sha256": string
  "path": string | null
  "report": Record<string, unknown>
  "status": "completed" | "failed"
  [key: string]: unknown
}

export type PostProcessingExports = {
  "exports": Array<PostProcessingExportHistory>
  [key: string]: unknown
}

export type PostProcessingInterval = {
  "ccd": number
  "end_frame": number
  "format": "edt" | "cmt"
  "frame_count": number
  "frames": Array<IntervalFrame>
  "id": string
  "mean": IntervalMean
  "measure_time": string | null
  "phase": string
  "points_per_ccd": number
  "source_sha256": string
  "start_frame": number
  [key: string]: unknown
}

export type PostProcessingRecalculation = {
  "id": string
  "input_sha256": string
  "report": Record<string, unknown>
  "result": RecalculationResult
  "result_sha256"?: string | null
  "status": "completed" | "blocked" | "failed"
  [key: string]: unknown
}

export type PostProcessingRecalculationOptions = {
  "curve_snapshots": Array<RecalculationCurveOption>
  "methods": Array<RecalculationMethod>
  "next_curve"?: number
  "next_result"?: number
  "next_sample"?: number
  "sources": Array<RecalculationSource>
  [key: string]: unknown
}

export type PostProcessingRecalculations = {
  "runs": Array<PostProcessingRecalculation>
  [key: string]: unknown
}

export type PostProcessingRecord = {
  "band_name": string | null
  "ccd_count": number
  "ccd_indices": Array<number>
  "details": Record<string, unknown>
  "format": "edt" | "cmt"
  "frame_count": number
  "id": string
  "ignition": FullTimeIgnition
  "kind": "raw"
  "layout": Record<string, unknown>
  "measure_time": string | null
  "points_per_ccd": number
  "record_index": number
  "sample_name": string | null
  "sample_no": number | null
  "source_sha256": string
  [key: string]: unknown
}

export type PostProcessingRecords = {
  "records": Array<PostProcessingRecord>
  [key: string]: unknown
}

export type RecalculatedLine = {
  "acquisition_sample_id"?: number
  "acquisition_task_id"?: number
  "calculated_value": number
  "ccd_point"?: number | null
  "content_status"?: "below" | "within" | "above" | null
  "curve_snapshot_id": number
  "curve_variant_sha256"?: string
  "line_id": string
  "position_source"?: string | null
  "quantitative_signal": number
  "range_label"?: string
  "range_limited"?: boolean
  "range_max"?: number
  "range_min"?: number
  "range_status"?: "below" | "within" | "above"
  "repeat_index"?: number
  "sample_name": string
  "source_record_id"?: string
  [key: string]: unknown
}

export type RecalculatedSource = {
  "analysis_run_id"?: number | null
  "id": string
  "lines": Array<RecalculatedLine>
  "source_sha256": string | null
  "status": "partial" | "recalculated"
  [key: string]: unknown
}

export type RecalculationCurveDetail = {
  "decimal_places": number
  "element": string
  "line_id": string
  "snapshot": AnalysisCurveSnapshot
  "unit": string
  "wavelength_nm": number
  [key: string]: unknown
}

export type RecalculationCurveOption = {
  "calculation_profile": "legacy_2_0_2" | "modern_v1"
  "coordinate_type": "normal" | "logarithmic"
  "curve_source"?: "method_standards"
  "element"?: string
  "fit_mode": "linear" | "quadratic" | "cubic" | "spline"
  "id": number
  "line_id": string
  "method_name": string
  "method_version": number
  "method_version_id": number
  "result_sha256": string
  "wavelength_nm"?: number
  [key: string]: unknown
}

export type RecalculationCurveVariant = {
  "coordinate_type": "normal" | "logarithmic"
  "fit": Record<string, unknown>
  "fit_mode": "linear" | "quadratic" | "cubic" | "spline"
  "line_id": string
  "points": Array<AnalysisCurvePoint>
  "result_sha256": string
  [key: string]: unknown
}

export type RecalculationIssue = {
  "code": string
  "id": string
  "message"?: string
  [key: string]: unknown
}

export type RecalculationMethod = {
  "legacy_modified_at": LegacyMethodTimestamp | string | null
  "method_id": number
  "method_version_id": number
  "name": string
  "version": number
  [key: string]: unknown
}

export type RecalculationResult = {
  "blocked"?: Array<RecalculationIssue>
  "calculation_profile"?: "legacy_2_0_2" | "modern_v1"
  "curve_snapshot_ids"?: Array<number>
  "curve_variants"?: Record<string, RecalculationCurveVariant>
  "discarded_sources"?: Array<string>
  "method_version_id"?: number
  "retained_analysis_run_ids"?: Array<number>
  "sources"?: Array<RecalculatedSource>
  [key: string]: unknown
}

export type RecalculationSource = {
  "format"?: string
  "id": string
  "kind": "result" | "sample"
  "label": string
  "measure_time": string | null
  "method_id"?: number | null
  "method_match_status"?: string | null
  "method_version_id"?: number | null
  "original_name"?: string | null
  "pdt_issue"?: string
  "pdt_versions"?: Array<number>
  "repeat_index"?: number
  "source_sha256": string | null
  "task_id"?: number
  [key: string]: unknown
}

export type ReportExportResponse = {
  "byte_length": number
  "content_base64"?: string
  "content_sha256": string
  "dispatch_status"?: "queued"
  "filename"?: string
  "format": string
  "id": string
  "media_type": string
  "page_count": number
  "path": string | null
  "report_id": number
  "status": "completed" | "prepared"
  [key: string]: unknown
}

export type ReportModelResponse = {
  "arrangement": "standard" | "exchange"
  "columns": Array<string>
  "filters": Record<string, unknown>
  "legacy_sources"?: Array<FrozenDatSource>
  "provenance_note"?: string
  "rows": Array<LegacyDatReportRow | AnalysisReportRow>
  "runs": Array<Record<string, unknown>>
  "source_kind"?: "legacy_dat"
  "table_layout"?: "legacy_matrix" | "detail"
  [key: string]: unknown
}

export type ReportResponse = {
  "arrangement": "standard" | "exchange"
  "created_at": string
  "filter": Record<string, unknown>
  "first_legacy_result_id"?: number | null
  "id": number
  "model": ReportModelResponse
  "model_sha256": string
  "report_number": string
  "source_run_ids": Array<number>
  "status": string
  "template_id": number
  "template_key": string
  "template_name": string
  "template_version": number
  "updated_at": string
  "version": number
  [key: string]: unknown
}

export type ReportSampleHistory = {
  "capture_name"?: string | null
  "id": number
  "sample_name_original": string | null
  [key: string]: unknown
}

export type ReportSourceResponse = {
  "id": number
  "measure_time": string | null
  "sample_names": Array<string>
  "source_sha256": string
  [key: string]: unknown
}

export type ReportSummaryResponse = {
  "arrangement": "standard" | "exchange"
  "created_at": string
  "filter": Record<string, unknown>
  "first_legacy_result_id"?: number | null
  "id": number
  "model_sha256": string
  "report_number": string
  "source_run_ids": Array<number>
  "status": string
  "template_id": number
  "updated_at": string
  "version": number
  [key: string]: unknown
}

export type SampleQueueItemResponse = {
  "created_at": string
  "expanded_bands": number
  "id": number
  "position": number
  "post_name": string | null
  "pre_name": string
  "queue_id": number
  "repeats": number
  "source_name": string
  "spectrum_hash": string | null
  "updated_at": string
  [key: string]: unknown
}

export type SampleQueueResponse = {
  "created_at": string
  "created_by": number | null
  "expanded_bands": number
  "id": number
  "items": Array<SampleQueueItemResponse>
  "name": string
  "name_length": 10 | 12 | 20
  "record_count": number
  "source_sha256": string | null
  "status": "draft" | "ready" | "completed"
  "updated_at": string
  [key: string]: unknown
}

export type SpectralLineOptionsResponse = {
  "coordinate_types": Array<CoordinateTypeOption>
  "element_symbols": Array<string>
  "fit_modes": Array<FitModeOption>
  "internal_standard_modes": Array<InternalStandardModeOption>
  "limits": Record<string, Array<number> | number>
  "line_types": Array<SpectralLineTypeOption>
  "peak_modes": Array<PeakModeOption>
  [key: string]: unknown
}

export type SpectralLineTypeOption = {
  "label": string
  "value": "baseline" | "analysis" | "internal_standard" | "positioning"
  [key: string]: unknown
}

export type SpectrumCalibrationPosition = {
  "ccd": number | null
  "element": string
  "id": string
  "offset_points": number | null
  "point": number | null
  "reference": boolean
  "reference_shift": number | null
  "wavelength_nm": number | null
  [key: string]: unknown
}

export type SpectrumCalibrationResponse = {
  "positions": Array<SpectrumCalibrationPosition>
  [key: string]: unknown
}

export type SpectrumCcd = {
  "index": number
  "points": Array<SpectrumPoint>
  "position": number
  [key: string]: unknown
}

export type SpectrumCcdColumns = {
  "index": number
  "position": number
  "steps": Array<number>
  "values": Array<number>
  "wavelengths_nm": Array<number | null>
  [key: string]: unknown
}

export type SpectrumConcentrationPreview = {
  "method_name": string
  "method_notice"?: string
  "method_version": number
  "rows": Array<SpectrumConcentrationRow>
  [key: string]: unknown
}

export type SpectrumConcentrationRow = {
  "ccd_index": number | null
  "code": string | null
  "concentration": number | null
  "content_status"?: "below" | "within" | "above" | null
  "curve_source": "published" | "method_standards" | null
  "decimal_places": number
  "element": string
  "expected_point_index": number | null
  "line_id": string
  "message": string | null
  "peak_fallback"?: string
  "peak_found": boolean | null
  "point_index": number | null
  "quantitative_signal"?: number | null
  "range_label"?: string
  "range_limited"?: boolean
  "range_max"?: number
  "range_min"?: number
  "range_status"?: "below" | "within" | "above"
  "raw_intensity": number | null
  "unit": string
  "wavelength_nm": number
  [key: string]: unknown
}

export type SpectrumDisplayProfile = {
  "id": number
  "name": string
  "screen_resolution_px": number
  "screen_width_mm": number
  [key: string]: unknown
}

export type SpectrumExposure = {
  "count": number
  "end": number
  "start": number
  [key: string]: unknown
}

export type SpectrumFileSummary = {
  "format": string
  "id": string
  "key": string
  "kind": "raw" | "result" | "sample"
  "record_count": number
  "source_filename": string | null
  "source_sha256": string
  "task_id": number | null
  "task_kind": "sample" | "evaporation" | null
  "task_name": string | null
  [key: string]: unknown
}

export type SpectrumFrameDetail = {
  "ccd": SpectrumCcd
  "frame_count": number
  "index": number
  "phase": string
  [key: string]: unknown
}

export type SpectrumIntegration = {
  "integration": number
  "phase": "burn" | "dark"
  "value": number
  [key: string]: unknown
}

export type SpectrumObservationLine = {
  "ccd_index": number | null
  "element": string
  "exposure_end_frame"?: number | null
  "exposure_start_frame"?: number | null
  "id": string
  "line_type"?: string | null
  "point_index": number | null
  "theoretical_wavelength_nm"?: number
  "wavelength_nm": number
  [key: string]: unknown
}

export type SpectrumPoint = {
  "adc"?: number
  "back"?: number
  "peak"?: number
  "point_index": number
  "repeat_index"?: number | null
  "sample_index"?: number | null
  "sample_name"?: string | null
  "step"?: number
  "value"?: number
  "wavelength_nm"?: number | null
  "x"?: number
  [key: string]: unknown
}

export type SpectrumPointCopy = {
  "sha256": string
  "text": string
  [key: string]: unknown
}

export type SpectrumPointDetails = {
  "burn_count": number
  "burn_cycle_seconds": number | null
  "ccd_index": number
  "dark_count": number
  "dark_cycle_seconds": number | null
  "point_index": number
  "pre_excitation_seconds": number | null
  "record_id": string
  "rows": Array<SpectrumIntegration>
  "sample_name": string
  "sha256": string
  "source_sha256": string
  "wavelength_nm": number | null
  [key: string]: unknown
}

export type SpectrumPointFrames = {
  "burn_count": number
  "burn_cycle_seconds": number | null
  "ccd_index": number
  "dark_count": number
  "dark_cycle_seconds": number | null
  "frames_base64": string
  "point_count": number
  "pre_excitation_seconds": number | null
  "record_id": string
  "sample_name": string
  "source_sha256": string
  "wavelengths_nm"?: Array<number | null>
  [key: string]: unknown
}

export type SpectrumPrintResponse = {
  "status": "ready"
  "visible_range": SpectrumVisibleRange
  [key: string]: unknown
}

export type SpectrumRecordResponse = {
  "angle_deg"?: number | null
  "bad_frame_indices"?: Array<Record<string, unknown>>
  "band_count"?: number
  "band_id"?: number | null
  "band_name"?: string | null
  "ccd"?: SpectrumCcd
  "ccd_columns"?: SpectrumCcdColumns
  "compensation_notice"?: string
  "coordinate_system"?: string
  "exposure_segment"?: SpectrumExposure | null
  "exposure_segments"?: Array<Record<string, number>>
  "format": string
  "frame_detail"?: SpectrumFrameDetail | null
  "id": string
  "ignition"?: Record<string, unknown>
  "intensity_mode"?: "stored" | "legacy_2_0_2"
  "kind": "raw" | "result" | "sample"
  "layout"?: Record<string, unknown>
  "line"?: SpectrumResultLine
  "line_count"?: number
  "matrix_kind"?: string | null
  "matrix_order"?: string | null
  "measure_time": string | null
  "method_compatible"?: boolean
  "method_id"?: number | null
  "method_notice"?: string
  "method_version"?: number | null
  "observation_lines"?: Array<SpectrumObservationLine>
  "record_index": number
  "reference_offset_points"?: number
  "reference_step"?: number | null
  "repeat_index"?: number
  "sample_name"?: string | null
  "sample_name_original"?: string | null
  "sample_names"?: Array<string>
  "sample_no"?: number | null
  "sample_reps"?: Array<number>
  "sample_rows"?: Array<Record<string, unknown>>
  "source_sha256": string
  "storage_mode"?: string
  "task_id"?: number
  "task_kind"?: "sample" | "evaporation"
  "task_name"?: string
  "turn_index"?: number | null
  [key: string]: unknown
}

export type SpectrumRecordSummary = {
  "angle_deg"?: number | null
  "available"?: Record<string, boolean>
  "band_count"?: number
  "band_id"?: number | null
  "band_name": string | null
  "burn_count"?: number | null
  "ccd_count"?: number
  "compensation_notice"?: string
  "coordinate_system"?: string
  "file_group_key"?: string
  "file_group_name"?: string
  "format": string
  "frame_count"?: number | null
  "id": string
  "kind": "raw" | "result" | "sample"
  "line_count"?: number
  "matrix_kind"?: string | null
  "measure_time": string | null
  "method_id"?: number | null
  "method_version"?: number | null
  "points_per_ccd"?: number
  "record_index": number
  "repeat_index"?: number
  "sample_count"?: number
  "sample_name": string | null
  "sample_name_original"?: string | null
  "sample_names"?: Array<string>
  "sample_no"?: number | null
  "source_sha256": string
  "storage_mode"?: string
  "task_id"?: number
  "task_kind"?: "sample" | "evaporation"
  "task_name"?: string
  "turn_bands"?: Array<SpectrumTurnBand>
  "turn_index"?: number | null
  [key: string]: unknown
}

export type SpectrumResultLine = {
  "index": number
  "points": Array<SpectrumPoint>
  [key: string]: unknown
}

export type SpectrumSampleNumberResponse = {
  "number_group"?: string | null
  "record_id": string
  "sample_name": string | null
  "sample_no": number
  [key: string]: unknown
}

export type SpectrumSampleNumbersResponse = {
  "records": Array<SpectrumSampleNumberResponse>
  "revision": string
  [key: string]: unknown
}

export type SpectrumTurnBand = {
  "angle_deg": number
  "ccd_index": number
  "storage_mode": string
  "turn_index": number
  [key: string]: unknown
}

export type SpectrumVisibleRange = {
  "x_max": number
  "x_min": number
  "y_max": number
  "y_min": number
  [key: string]: unknown
}

export type SpectrumWorkbenchCalibrationResponse = {
  "positions": Array<SpectrumWorkbenchPosition>
  [key: string]: unknown
}

export type SpectrumWorkbenchPosition = {
  "ccd": number | null
  "element": string
  "expected_point": number | null
  "found": boolean | null
  "id": string
  "offset_points": number | null
  "point": number | null
  "reference": boolean
  "reference_shift": number | null
  "wavelength_nm": number | null
  [key: string]: unknown
}

export type CoreResponses = {
  "DELETE /api/v1/dispersion/tasks/{task_id}/lines/{line_id}": DispersionLineDeletion
  "DELETE /api/v1/methods/{method_id}": MethodDeletionResponse
  "DELETE /api/v1/methods/{method_id}/lines/{line_id}": MethodResponse
  "DELETE /api/v1/sample-queues/{queue_id}/items/{item_id}": SampleQueueResponse
  "GET /api/v1/acquisitions/tasks": Array<AcquisitionTaskResponse>
  "GET /api/v1/acquisitions/tasks/{task_id}": AcquisitionTaskResponse
  "GET /api/v1/acquisitions/tasks/{task_id}/observation-point-frames": SpectrumPointFrames
  "GET /api/v1/analyses/completed-samples/{sample_id}/concentrations": CompletedSampleConcentrations
  "GET /api/v1/analyses/options": AnalysisOptionsResponse
  "GET /api/v1/analyses/run-summaries": Array<AnalysisRunSummary>
  "GET /api/v1/analyses/runs": Array<AnalysisRunResponse>
  "GET /api/v1/analyses/runs/{run_id}": AnalysisRunResponse
  "GET /api/v1/analyses/runs/{run_id}/spectra/{sample_position}": AnalysisSpectrumResponse
  "GET /api/v1/analyses/runs/{run_id}/spectra/{sample_position}/calibration": AnalysisCalibrationPreview
  "GET /api/v1/analyses/runs/{run_id}/spectra/{sample_position}/point-details": SpectrumPointDetails | SpectrumPointFrames
  "GET /api/v1/auth/me": CurrentUserResponse
  "GET /api/v1/auth/status": AuthStatusResponse
  "GET /api/v1/dispersion/bindings": Array<DispersionBindingSummary>
  "GET /api/v1/dispersion/calibrations/{calibration_version_id}": DispersionCalibrationResponse
  "GET /api/v1/dispersion/options": DispersionOptionsResponse
  "GET /api/v1/dispersion/tasks": Array<DispersionTaskResponse>
  "GET /api/v1/dispersion/tasks/{task_id}": DispersionTaskResponse
  "GET /api/v1/dispersion/tasks/{task_id}/coordinate": DispersionCoordinateResponse
  "GET /api/v1/dispersion/tasks/{task_id}/frames": Array<DispersionFrameResponse>
  "GET /api/v1/dispersion/tasks/{task_id}/observation-spectrum": DispersionObservationResponse
  "GET /api/v1/dispersion/tasks/{task_id}/point-details": SpectrumPointDetails | SpectrumPointFrames
  "GET /api/v1/methods": Array<MethodResponse>
  "GET /api/v1/methods/current": MethodCurrentResponse
  "GET /api/v1/methods/options": MethodOptionsResponse
  "GET /api/v1/methods/{method_id}": MethodResponse
  "GET /api/v1/methods/{method_id}/lines": MethodLineCollectionResponse
  "GET /api/v1/methods/{method_id}/versions": Array<MethodVersion>
  "GET /api/v1/postprocessing/conversions": PostProcessingConversions
  "GET /api/v1/postprocessing/edt-records": PostProcessingRecords
  "GET /api/v1/postprocessing/exports": PostProcessingExports
  "GET /api/v1/postprocessing/raw/{record_id}/interval": PostProcessingInterval
  "GET /api/v1/postprocessing/recalculation-curves/{snapshot_id}": RecalculationCurveDetail
  "GET /api/v1/postprocessing/recalculation-options": PostProcessingRecalculationOptions
  "GET /api/v1/postprocessing/recalculations": PostProcessingRecalculations
  "GET /api/v1/reports": Array<ReportSummaryResponse>
  "GET /api/v1/reports/legacy-sources": Array<ReportSourceResponse>
  "GET /api/v1/reports/{report_id}": ReportResponse
  "GET /api/v1/roles": Array<ListedRoleResponse>
  "GET /api/v1/sample-queues": Array<SampleQueueResponse>
  "GET /api/v1/sample-queues/current": SampleQueueResponse | null
  "GET /api/v1/sample-queues/{queue_id}": SampleQueueResponse
  "GET /api/v1/spectra/display-profiles": Array<SpectrumDisplayProfile>
  "GET /api/v1/spectra/files": Array<SpectrumFileSummary>
  "GET /api/v1/spectra/overlay": Array<SpectrumRecordResponse>
  "GET /api/v1/spectra/records": Array<SpectrumRecordSummary>
  "GET /api/v1/spectra/sample-numbers": SpectrumSampleNumbersResponse
  "GET /api/v1/spectra/{record_id}": SpectrumRecordResponse
  "GET /api/v1/spectra/{record_id}/calibration": SpectrumCalibrationResponse
  "GET /api/v1/spectra/{record_id}/concentrations": SpectrumConcentrationPreview
  "GET /api/v1/spectra/{record_id}/point-details": SpectrumPointDetails | SpectrumPointFrames
  "GET /api/v1/spectral-lines/options": SpectralLineOptionsResponse
  "GET /api/v1/users": Array<ListedUserResponse>
  "GET /api/v1/workspace/state": MethodCurrentResponse
  "PATCH /api/v1/dispersion/tasks/{task_id}/gaps/{gap_index}": DispersionTaskResponse
  "PATCH /api/v1/dispersion/tasks/{task_id}/lines/{line_id}/wavelength": DispersionLineResponse
  "PATCH /api/v1/methods/{method_id}": MethodResponse
  "PATCH /api/v1/methods/{method_id}/lines/{line_id}": MethodResponse
  "PATCH /api/v1/roles/{role_id}": AccountUpdateResponse
  "PATCH /api/v1/sample-queues/{queue_id}": SampleQueueResponse
  "PATCH /api/v1/users/{user_id}": AccountUpdateResponse
  "POST /api/v1/acquisitions/evaporation-sessions": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/sample-sessions": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/discard": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/intervene": AcquisitionInterventionResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/next-band": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/next-unnamed": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/pause": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/preheat": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/queue-sample": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/resume": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/retest": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/samples/{sample_id}/rename": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/start": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/step": AcquisitionTaskResponse
  "POST /api/v1/acquisitions/tasks/{task_id}/stop": AcquisitionTaskResponse
  "POST /api/v1/analyses/completed-samples/{sample_id}/concentrations": CompletedSampleConcentrations
  "POST /api/v1/analyses/legacy-sources": AnalysisLegacyImportResponse
  "POST /api/v1/analyses/runs": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/cancel": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/curves/{line_id}/actions": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/curves/{line_id}/fit": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/curves/{line_id}/publish": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/intervene": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/quality/decisions": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/quality/recalculate": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/results/merge": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/spectra/{sample_position}/calibration": AnalysisSavedCalibration
  "POST /api/v1/analyses/runs/{run_id}/spectra/{sample_position}/calibration/preview": AnalysisCalibrationPreview
  "POST /api/v1/analyses/runs/{run_id}/spectra/{sample_position}/point-details/copy": SpectrumPointCopy
  "POST /api/v1/analyses/runs/{run_id}/start": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/step": AnalysisRunResponse
  "POST /api/v1/analyses/sample-numbers/read": AnalysisNumberFileResponse
  "POST /api/v1/auth/bootstrap": BootstrapResponse
  "POST /api/v1/auth/login": AuthSessionResponse
  "POST /api/v1/auth/reset-admin": AccountUpdateResponse
  "POST /api/v1/auth/resume": AuthSessionResponse
  "POST /api/v1/dispersion/calibrations/{calibration_id}/manage": DispersionManagementResponse
  "POST /api/v1/dispersion/calibrations/{calibration_version_id}/bind": DispersionBindingResponse
  "POST /api/v1/dispersion/calibrations/{calibration_version_id}/publish": DispersionCalibrationResponse
  "POST /api/v1/dispersion/calibrations/{calibration_version_id}/save": DispersionCalibrationResponse
  "POST /api/v1/dispersion/capture-sessions": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/calibrations/fit": DispersionCalibrationResponse
  "POST /api/v1/dispersion/tasks/{task_id}/line-points": DispersionLineResponse
  "POST /api/v1/dispersion/tasks/{task_id}/lines": DispersionLineResponse
  "POST /api/v1/dispersion/tasks/{task_id}/lines/locate-all": DispersionLocationsResponse
  "POST /api/v1/dispersion/tasks/{task_id}/lines/{line_id}/locate": DispersionLineResponse
  "POST /api/v1/dispersion/tasks/{task_id}/lines/{line_id}/move": DispersionLineResponse
  "POST /api/v1/dispersion/tasks/{task_id}/lines/{line_id}/position": DispersionLineResponse
  "POST /api/v1/dispersion/tasks/{task_id}/lines/{line_id}/position/restore": DispersionLineResponse
  "POST /api/v1/dispersion/tasks/{task_id}/lines/{line_id}/position/save": DispersionLineResponse
  "POST /api/v1/dispersion/tasks/{task_id}/next-band": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/pause": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/point-details/copy": SpectrumPointCopy
  "POST /api/v1/dispersion/tasks/{task_id}/positions/{action}": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/preheat": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/resume": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/retest": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/start": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/step": DispersionTaskResponse
  "POST /api/v1/dispersion/tasks/{task_id}/stop": DispersionTaskResponse
  "POST /api/v1/methods": MethodResponse
  "POST /api/v1/methods/current": MethodCurrentResponse
  "POST /api/v1/methods/reference-offset": MethodOffsetResponse
  "POST /api/v1/methods/{method_id}/copy": MethodResponse
  "POST /api/v1/methods/{method_id}/legacy-semantics": MethodResponse
  "POST /api/v1/methods/{method_id}/lines": MethodResponse
  "POST /api/v1/methods/{method_id}/lines/detect": LineDetectabilityResponse
  "POST /api/v1/methods/{method_id}/lines/reorder": MethodResponse
  "POST /api/v1/methods/{method_id}/open": MethodResponse
  "POST /api/v1/methods/{method_id}/pause": MethodResponse
  "POST /api/v1/methods/{method_id}/publish": MethodResponse
  "POST /api/v1/methods/{method_id}/resume": MethodResponse
  "POST /api/v1/methods/{method_id}/save": MethodResponse
  "POST /api/v1/postprocessing/conversions": PostProcessingConversion
  "POST /api/v1/postprocessing/exports": PostProcessingExport
  "POST /api/v1/postprocessing/recalculation-curves/{snapshot_id}/fit": RecalculationCurveDetail
  "POST /api/v1/postprocessing/recalculations": PostProcessingRecalculation
  "POST /api/v1/reports": ReportResponse
  "POST /api/v1/reports/{report_id}/confirm": ReportResponse
  "POST /api/v1/reports/{report_id}/exports": ReportExportResponse
  "POST /api/v1/roles": CreatedRoleResponse
  "POST /api/v1/sample-queues": SampleQueueResponse
  "POST /api/v1/sample-queues/import": ImportedSampleQueueResponse
  "POST /api/v1/sample-queues/{queue_id}/clear": SampleQueueResponse
  "POST /api/v1/sample-queues/{queue_id}/items/{item_id}/rename": SampleQueueResponse
  "POST /api/v1/spectra/{record_id}/calibration": SpectrumWorkbenchCalibrationResponse
  "POST /api/v1/spectra/{record_id}/point-details/copy": SpectrumPointCopy
  "POST /api/v1/spectra/{record_id}/print": SpectrumPrintResponse
  "POST /api/v1/users": CreatedUserResponse
  "POST /api/v1/users/{user_id}/reset-password": AccountUpdateResponse
  "PUT /api/v1/analyses/intensity-output/defaults": AnalysisIntensityDefaultsResponse
  "PUT /api/v1/dispersion/defaults": DispersionDefaultsResponse
  "PUT /api/v1/sample-queues/current": SampleQueueResponse | null
  "PUT /api/v1/spectra/sample-numbers": SpectrumSampleNumbersResponse
}

export type CoreResponse<Route extends keyof CoreResponses> = CoreResponses[Route]
