import { useMemo, useState } from 'react'
import type { CmtPreview } from '../../api/cmtOpening'
import { SpectrumPlot, type SpectrumPlotCursor } from '../../components/SpectrumPlot'

const ignore = () => {}

export function CmtOpeningPreview({ data, saving }: { data: CmtPreview; saving: boolean }) {
  const [cursor, setCursor] = useState<SpectrumPlotCursor | null>(null)
  const curves = useMemo(() => [{
    id: 'preview', label: data.sample_name, color: '#1c68b2', priority: true,
    data: data.values.map((value, index) => ({ point: { point_index: index, value }, x: index + 1, y: value })),
  }], [data])
  const peak = useMemo(() => data.values.reduce((max, y) => Math.max(max, y), 1), [data])
  return <section className="cmt-opening-preview" aria-label="首条谱图预览" data-testid="cmt-preview">
    <header>
      <strong>首条预览</strong>
      <span className="cmt-preview-sample" title={data.sample_name}>{data.sample_name ? `样品 ${data.sample_name}` : `记录 ${data.band_id}`}</span>
      <span>CCD {data.ccd_index + 1}　曝光区间 {data.exposure.start}–{data.exposure.end}</span>
      <span role="status">{saving ? '正在校验并保存完整文件…' : '已保存，正在载入记录…'}</span>
    </header>
    <SpectrumPlot fitContainer stretch curves={curves} frameIdentity={data.source_sha256}
      xStart={1} xEnd={Math.max(2, data.values.length)} yStart={0} yEnd={peak}
      xAxisLabel="CCD 点位" yAxisLabel="旧版积分强度" tool="crosshair" cursor={cursor} locked={false}
      onCursor={setCursor} onToggleLock={ignore} onBoxSelect={ignore} onPan={ignore} onZoomY={ignore} />
  </section>
}
