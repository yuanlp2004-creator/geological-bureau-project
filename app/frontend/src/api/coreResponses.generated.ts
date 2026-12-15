// Generated from FastAPI OpenAPI by app/tools/generate_api_contract.py.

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

export type AcquisitionSampleResponse = {
  "bands": Array<AcquisitionBandSummary>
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
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
  "sample_name_original": string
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
  "control_adaptations": Array<AnalysisControlAdaptation>
  "decimal_places": number
  "element": string
  "line_id": string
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
  "last_decision_id": number | null
  "line_result_id": number
  "repeat_index": number
  "sample_position": number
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

export type AnalysisRepeatDefaults = {
  "control_repeats": number
  "sample_repeats": number
  "standard_repeats": number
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

export type AnalysisSampleNumber = {
  "name": string
  "repeats": number
}

export type AnalysisSampleOption = {
  "acquisition_task_id": number
  "acquisition_task_name": string
  "id": number
  "input_sha256": string | null
  "method_id": number | null
  "method_version": number | null
  "method_version_id": number
  "repeat_index": number
  "sample_kind": "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "sample_name": string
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

export type AnalysisSnapshotSample = {
  "bands"?: Array<AcquisitionBandSummary>
  "id": number
  "name"?: string
  "numbered_kind"?: "evaporation" | "blank" | "normal" | "standard" | "test" | "preheat"
  "numbered_repeat_index"?: number
  "result_sha256"?: string | null
  "sample_group_position"?: number
  [key: string]: unknown
}

export type AnalysisWindowPoint = {
  "point_index": number
  "value": number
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

export type MeasurementAnchor = {
  "ccd_index": number
  "measured_point": number
  "turn_index"?: number
  [key: string]: unknown
}

export type MeasurementCalibrationResponse = {
  "allow_ccd_drift_um": number
  "lines_source_key": string
  "manual_points"?: Record<string, number> | null
  "passes"?: number
  "positions": Record<string, MeasurementAnchor>
  "reference_source_key": string
  "sample_position": number
}

export type CoreResponses = {
  "GET /api/v1/acquisitions/tasks": Array<AcquisitionTaskResponse>
  "GET /api/v1/acquisitions/tasks/{task_id}": AcquisitionTaskResponse
  "GET /api/v1/analyses/options": AnalysisOptionsResponse
  "GET /api/v1/analyses/runs": Array<AnalysisRunResponse>
  "GET /api/v1/analyses/runs/{run_id}": AnalysisRunResponse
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
  "POST /api/v1/analyses/runs/{run_id}/start": AnalysisRunResponse
  "POST /api/v1/analyses/runs/{run_id}/step": AnalysisRunResponse
}

export type CoreResponse<Route extends keyof CoreResponses> = CoreResponses[Route]
