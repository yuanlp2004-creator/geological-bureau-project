import { useEffect, useState, type ComponentProps } from 'react'
import { api, saveFile, type DispersionTask } from '../../api'
import type { SpectrumPrintOptions } from '../../api/spectrumViewer'
import { CaptureSpectrumPrint } from '../acquisition/CaptureSpectrumPrint'
import { SpectrumInspector, type SpectrumViewRange } from '../../components/SpectrumInspector'
import { dispersionPointOrigin as pointOrigin, positionMarkers } from './dispersionView'

type Props = {
  recordNumber: number
  onToast: (message: string) => void
  displayName: string
  token: string
  active: DispersionTask
  ccd: number
  onPick: (point: number | null) => void
  view: 'capture' | 'curve'
  showSavedSpectrum: boolean
  focusPoint?: number | null
  focusRevision?: number
  selectLine: (id: number) => void
  selectedLine: number | null
  chooseCcd: (ccd: number) => void
  exposure: { start: number; end: number }
  bandNavigation: NonNullable<ComponentProps<typeof SpectrumInspector>['bandNavigation']>
  context: NonNullable<ComponentProps<typeof SpectrumInspector>['context']>
  canPrint: boolean
}

type Observation = { key: string; points: number[]; nativeX?: number[]; error?: string }
const emptyPoints: number[] = []

function nativeCoordinate(coordinates: number[], point: number) {
  const position = Math.max(0, Math.min(coordinates.length - 1, point))
  const low = Math.floor(position)
  return coordinates[low] + (coordinates[Math.ceil(position)] - coordinates[low]) * (position - low)
}

export function DispersionSpectrum({
  token, active, ccd, onPick, view, showSavedSpectrum, onToast, displayName, recordNumber, chooseCcd,
  bandNavigation, exposure: { start, end }, focusPoint, focusRevision, selectLine, selectedLine, context, canPrint
}: Props) {
  const [printing, setPrinting] = useState(false)
  const [printView, setPrintView] = useState<SpectrumViewRange>()
  const [observation, setObservation] = useState<Observation | null>(null)
  const curveView = view === 'curve'
  const showRecordBanner = curveView || (showSavedSpectrum && active.status === 'completed')
  const sourceRecordId = Number(active.condition.source_record_id)
  const rawRecord = sourceRecordId > 0 ? `raw:${sourceRecordId}` : null
  const slot = active.ccd_indices.indexOf(ccd)
  const key = `${active.id}:${rawRecord}:${ccd}:${start}:${end}:${active.burn_frames_captured}`
  const snapshot = showSavedSpectrum && observation?.key === key ? observation : null
  const { id } = active
  useEffect(() => {
    setPrintView(undefined)
    if (!showSavedSpectrum || slot < 0) return
    let cancelled = false
    const read = rawRecord
      ? api.spectrum(token, rawRecord, {
        ccd: slot, detail: 'summary', exposureStart: start, exposureEnd: end, intensityMode: 'legacy_2_0_2'
      }).then(record => {
        const data = record.ccd?.points ?? []
        return {
          points: data.map(point => point.value ?? 0),
          nativeX: data.map(point => point.wavelength_nm ?? point.step ?? point.point_index),
        }
      })
      : api.dispersionObservationSpectrum(token, id, ccd, start, end).then(record => ({ points: record.points }))
    void read.then(result => {
      if (!cancelled) setObservation({ key, ...result })
    }).catch(error => {
      if (!cancelled) setObservation({
        key, points: emptyPoints, error: error instanceof Error ? error.message : '读取区间谱图失败'
      })
    })
    return () => { cancelled = true }
  }, [token, showSavedSpectrum, key, rawRecord, slot, id, ccd, start, end])

  const render = async (range: SpectrumViewRange, options?: SpectrumPrintOptions) => {
      const nativeX = snapshot?.nativeX
      return rawRecord && nativeX?.length
        ? (await api.printSpectrumPdf(token, rawRecord, {
          ccd: slot, line: 0, mode: 'mean', reference_shift: 0,
          visible_x_min: nativeCoordinate(nativeX, range.xMin - pointOrigin), visible_x_max: nativeCoordinate(nativeX, range.xMax - pointOrigin),
          visible_y_min: range.yMin, visible_y_max: range.yMax, intensity_mode: 'legacy_2_0_2',
          selected_record_ids: [rawRecord], priority_record_id: rawRecord, frame_phase: 'burn', frame_index: 0,
          exposure_start: start, exposure_end: end, print_scope: 'visible', print_layers: ['grayscale', 'curve'],
          print_scale: 'fit_long', paper: 'A4', ...options
        })).blob
        : await api.printDispersionObservation(token, id, {
          ...options, ccd, exposure_start: start, exposure_end: end,
          x_min: range.xMin - pointOrigin, x_max: range.xMax - pointOrigin, y_min: range.yMin, y_max: range.yMax
        })
  }
  const print = async (range: SpectrumViewRange) => {
    if (!canPrint || printing || !snapshot?.points.length) return
    if (!curveView) return setPrintView(range)
    setPrinting(true)
    try {
      const blob = await render(range)
      const name = displayName.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')
      const path = await saveFile(blob, `色散-${name}-CCD${ccd + 1}.pdf`)
      onToast(path ? `谱图PDF已保存：${path}` : '已取消保存')
    } catch (error) {
      onToast(error instanceof Error ? error.message : '打印失败')
    } finally {
      setPrinting(false)
    }
  }

  const points = (showSavedSpectrum ? snapshot?.points : !curveView
    ? active.last_event?.ccds.find(item => item.ccd_index === ccd)?.points : undefined) ?? emptyPoints
  const pointDetails = slot >= 0 && (showSavedSpectrum || !curveView && active.burn_frames_captured > 0) ? {
    token, recordId: rawRecord ?? `dispersion:${id}`, ccd: rawRecord ? slot : ccd, sampleName: '', bandName: displayName,
    onToast, canOutput: canPrint && showSavedSpectrum,
    frameRevision: !showSavedSpectrum ? `${active.burn_frames_captured}:${active.dark_frames_captured}` : undefined,
  } : undefined
  const markers = curveView ? positionMarkers(active.lines, ccd, active.layout.points_per_ccd, selectLine).map(marker => ({
    ...marker, selected: marker.key.startsWith(`${selectedLine}-`)
  })) : undefined
  const source = showSavedSpectrum
    ? `曝光区间 ${start}–${end} · ${rawRecord || active.status === 'completed' ? '扣空白积分强度' : '燃烧帧均值'}`
    : active.condition.preheat ? '色散预热采集曲线（仅观察）' : '色散采集曲线'
  const emptyText = snapshot?.error || (showSavedSpectrum && !snapshot ? '正在读取区间谱图…'
    : curveView || ['completed', 'stopped', 'failed'].includes(active.status) ? '当前 CCD 没有可显示的已保存谱帧'
      : '开始采集后显示实时 CCD 曲线')
  return <div className={`dispersion-spectrum-view${curveView ? ' legacy-view-center' : ''}`}>
    {snapshot?.error && <p role="alert">{snapshot.error}</p>}
    <SpectrumInspector fitPlot iconToolbar classic={!curveView} captureView={!curveView}
      emptyHeading={curveView ? undefined : '暂无色散谱带'}
      focusPoint={focusPoint} focusRevision={focusRevision}
      yAxisLabel={showSavedSpectrum && (rawRecord || active.status === 'completed') ? '扣空白积分强度' : undefined} context={{ ...context, pointDetails }}
      onPrint={range => void print(range)}
      printDisabledReason={!canPrint ? '需要谱图导出权限' : printing ? '正在生成PDF'
        : !snapshot?.points.length ? '请选择已保存的曝光区间' : undefined}
      legacyTitle={showRecordBanner ? `记录号：[${recordNumber}]  谱带名称：[${displayName}]  CCD序号：[${ccd + 1}]  曝光区间：[${start}-${end}]` : undefined}
      physicalScale={{ pointWidthUm: active.layout.point_width_um, screenWidthMm: active.profile.screen_width_mm,
        screenResolutionPx: active.profile.screen_resolution_px }}
      ccdNavigation={{ current: ccd, indices: active.ccd_indices, choose: chooseCcd }} bandNavigation={bandNavigation}
      points={points} ccdIndex={ccd} pointOrigin={pointOrigin} label={`CCD ${ccd + 1} · ${source}`} markers={markers} onPick={onPick}
      emptyText={emptyText} />
    {printView && canPrint && snapshot?.points.length && <CaptureSpectrumPrint token={token}
      name={`色散-${displayName}-CCD${ccd + 1}`} render={options => render(printView, options)}
      onClose={() => setPrintView(undefined)} onToast={onToast} />}
  </div>
}
