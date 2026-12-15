import type { PostProcessingRecalculationOptions } from '../../api/postprocessing'

// The recalculation service interprets timestamps without offsets as UTC.
function timestamp(value?: string | null) {
  if (!value) return NaN
  return Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : value + 'Z')
}

export function pdtConfirmation(options: PostProcessingRecalculationOptions, selected: string[], version?: number) {
  const modified = options.methods.find(method => method.method_version_id === version)?.legacy_modified_at
  const date = timestamp(typeof modified === 'string' ? modified : modified?.value)
  if (!selected.length) return []
  const ids = new Set(selected)
  return options.sources.filter(source => ids.has(source.id) && source.kind === 'result'
    && (!source.format || source.format.toLowerCase() === 'pdt')).flatMap(source => {
      const measured = timestamp(source.measure_time)
      if (Number.isFinite(measured) && Number.isFinite(date)) {
        return measured < date ? [source.label + '（早于方法修改）'] : []
      }
      return [source.label + '（时间待核对）']
    })
}
