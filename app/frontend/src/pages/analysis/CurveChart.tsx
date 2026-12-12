import type { AnalysisCurveSnapshot } from '../../api'
import type { AnalysisCurvePoint } from '../../api/analysis'
import { useRef, useState, type MouseEvent, type PointerEvent } from 'react'
import { fractionalTicks } from '../../components/SimpleChartAxes'

const axisValue = (value: number, logarithmic: boolean) => logarithmic ? Math.log(value) : value
const validAxisValue = (value: number, logarithmic: boolean) => Number.isFinite(value) && (!logarithmic || value > 0)

function curveTicks(low: number, high: number, logarithmic: boolean) {
  if (low === high) return [low]
  // Legacy float32 fits can end one representable value beyond a round tick.
  // Only tidy the tick bounds when the shift is negligible on this axis.
  const cleanEdge = (edge: number) => {
    const rounded = Number(edge.toPrecision(6))
    const tolerance = Math.min(Math.abs(edge) * 2 ** -23, (high - low) * 1e-6)
    return Math.abs(rounded - edge) <= tolerance ? rounded : edge
  }
  const lower = cleanEdge(low), upper = cleanEdge(high)
  const decades = logarithmic ? Math.log10(upper) - Math.log10(lower) : 0
  if (decades < 1) {
    const ticks = [...new Set(fractionalTicks(lower, upper))].filter(value => value >= lower && value <= upper)
    return ticks.length >= 2 ? ticks : [low, high]
  }
  const ticks: number[] = []
  const factors = decades <= 2 ? [1, 2, 5] : [1]
  const step = Math.ceil(decades / 5)
  for (let power = Math.floor(Math.log10(lower)); power <= Math.ceil(Math.log10(upper)); power += step) {
    for (const factor of factors) {
      const value = Number(`${factor}e${power}`)
      if (value > 0 && value >= lower && value <= upper) ticks.push(value)
    }
  }
  return ticks.length >= 2 ? ticks : [low, high]
}

function tickLabel(value: number) {
  const magnitude = Math.abs(value)
  if (magnitude !== 0 && (magnitude < 0.0001 || magnitude >= 1e6)) return value.toExponential().replace('e+', 'e')
  return String(value)
}

export function curveChartLimits(snapshot: AnalysisCurveSnapshot | undefined, points: AnalysisCurvePoint[], logarithmic: boolean, legacy: boolean) {
  const chart = snapshot?.chart ?? []
  const standardValues = points.map((item) => item.standard_value).filter((value) => validAxisValue(value, logarithmic))
  const concentrations = [...standardValues, ...(legacy && standardValues.length ? [] : chart.map((item) => item.value))]
    .filter((value) => validAxisValue(value, logarithmic))
  const measured = points.flatMap((item) => item.adjusted_intensity == null ? [] : [item.adjusted_intensity])
  const intensities = (legacy && chart.length ? chart.map((item) => item.intensity) : [...measured, ...chart.map((item) => item.intensity)])
    .filter((value) => validAxisValue(value, logarithmic))
  return {
    hasConcentrations: concentrations.length > 0,
    hasIntensities: intensities.length > 0,
    valueMin: concentrations.length ? Math.min(...concentrations) : 1,
    valueMax: concentrations.length ? Math.max(...concentrations) : 10,
    intensityMin: intensities.length ? Math.min(...intensities) : 1,
    intensityMax: intensities.length ? Math.max(...intensities) : 10,
  }
}

export function CurveChart({
  snapshot, lineLabel, unit, points, logarithmic, legacy, selectedPoint, hoveredPoint,
  onSelectPoint, onHoverPoint, onPointContext, onAdjustPoint,
}: {
  snapshot: AnalysisCurveSnapshot | undefined
  lineLabel: string
  unit: string
  points: AnalysisCurvePoint[]
  logarithmic: boolean
  legacy: boolean
  selectedPoint: number
  hoveredPoint: number | null
  onSelectPoint: (index: number) => void
  onHoverPoint: (index: number | null) => void
  onPointContext?: (event: MouseEvent<HTMLButtonElement>, index: number) => void
  onAdjustPoint?: (index: number, intensity: number) => void
}) {
  const plot = useRef<HTMLDivElement>(null)
  const drag = useRef<{ pointer: number; index: number; startY: number; initial: number; scale: number } | null>(null)
  const [preview, setPreview] = useState<{ index: number; intensity: number } | null>(null)
  const { valueMin, valueMax, intensityMin, intensityMax, hasConcentrations, hasIntensities } = curveChartLimits(snapshot, points, logarithmic, legacy)
  const minX = axisValue(valueMin, logarithmic), minY = axisValue(intensityMin, logarithmic)
  const spanX = axisValue(valueMax, logarithmic) - minX
  const spanY = axisValue(intensityMax, logarithmic) - minY
  const x = (value: number) => spanX > 0 ? 100 * (axisValue(value, logarithmic) - minX) / spanX : 50
  const y = (value: number) => spanY > 0 ? 100 - 100 * (axisValue(value, logarithmic) - minY) / spanY : 50
  const coordinates = logarithmic ? '（对数坐标）' : ''
  const xTicks = hasConcentrations ? curveTicks(valueMin, valueMax, logarithmic) : []
  const yTicks = hasIntensities ? curveTicks(intensityMin, intensityMax, logarithmic) : []
  const fit = snapshot?.chart.filter((item) => validAxisValue(item.value, logarithmic) && validAxisValue(item.intensity, logarithmic)) ?? []
  const dragValue = (event: PointerEvent<HTMLButtonElement>) => {
    const active = drag.current
    if (!active || active.pointer !== event.pointerId || Math.abs(active.startY - event.clientY) < 3) return null
    const scaled = axisValue(active.initial, logarithmic) + (active.startY - event.clientY) * active.scale
    const intensity = logarithmic ? Math.exp(scaled) : scaled
    if (!Number.isFinite(intensity) || intensity <= (legacy ? 1e-5 : 0)) return null
    return { index: active.index, intensity }
  }
  const cancelDrag = () => { drag.current = null; setPreview(null) }
  return (
    <div className="standard-curve-chart">
      <div className="standard-curve-axis-head"><span>强度{coordinates}</span><span>{lineLabel}</span></div>
      <div ref={plot} className="standard-curve-grid" style={{
        marginInlineStart: `calc(${Math.max(3, ...yTicks.map(value => tickLabel(value).length))}ch + 9px)`,
        marginInlineEnd: `calc(${Math.max(1, ...xTicks.map(value => tickLabel(value).length)) / 2}ch + 4px)`,
      }}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="标准曲线">
          {xTicks.map(value => <path key={`x${value}`} d={`M${x(value)},0V100`} vectorEffect="non-scaling-stroke" />)}
          {yTicks.map(value => <path key={`y${value}`} d={`M0,${y(value)}H100`} vectorEffect="non-scaling-stroke" />)}
          {fit.length > 0 && <polyline points={fit.map((item) => `${x(item.value)},${y(item.intensity)}`).join(' ')}
            vectorEffect="non-scaling-stroke" />}
        </svg>
        {xTicks.map(value => <span className="standard-curve-x-tick" key={value} style={{left: `${x(value)}%`}}>{tickLabel(value)}</span>)}
        {yTicks.map(value => <span className="standard-curve-y-tick" key={value} style={{top: `${y(value)}%`}}>{tickLabel(value)}</span>)}
        {points.map((item) => {
          const intensity = preview?.index === item.point_index ? preview.intensity : item.adjusted_intensity
          if (intensity == null || !validAxisValue(intensity, logarithmic) || !validAxisValue(item.standard_value, logarithmic)) return null
          const selected = selectedPoint === item.point_index
          return <button key={item.point_index} className="standard-curve-dot" type="button"
            style={{ left: `${x(item.standard_value)}%`, top: `${Math.max(0, Math.min(100, y(intensity)))}%` }}
            data-active={item.active} data-draggable={Boolean(onAdjustPoint)} data-hovered={hoveredPoint === item.point_index}
            aria-pressed={selected} aria-label={`标准点 ${item.name}`}
            title={`${item.name} · 强度 ${intensity}${onAdjustPoint ? ' · 上下拖动调节强度' : ''}`} onClick={() => onSelectPoint(item.point_index)}
            onPointerEnter={() => onHoverPoint(item.point_index)} onPointerLeave={() => onHoverPoint(null)}
            onPointerDown={event => {
              if (!onAdjustPoint || event.button !== 0 || !event.isPrimary || !plot.current) return
              const height = plot.current.getBoundingClientRect().height
              if (!height) return
              const scale = (spanY > 0 ? spanY : Math.max(Math.abs(minY) * 0.1, 1)) / height
              drag.current = { pointer: event.pointerId, index: item.point_index, startY: event.clientY, initial: intensity, scale }
              event.currentTarget.setPointerCapture(event.pointerId)
              onSelectPoint(item.point_index)
            }}
            onPointerMove={event => { if (drag.current?.pointer === event.pointerId) setPreview(dragValue(event)) }}
            onPointerUp={event => {
              const value = dragValue(event)
              cancelDrag()
              if (value) onAdjustPoint?.(value.index, value.intensity)
            }}
            onPointerCancel={cancelDrag} onLostPointerCapture={cancelDrag}
            onContextMenu={onPointContext && (event => onPointContext(event, item.point_index))} />
        })}
        {preview && <output className="standard-curve-drag-value">修正强度 {preview.intensity.toFixed(3)}</output>}
      </div>
      <div className="standard-curve-axis-foot">含量{coordinates}{unit && `（${unit}）`}</div>
    </div>
  )
}
