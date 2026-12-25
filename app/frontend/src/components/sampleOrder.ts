// File dialogs may return alphabetic rather than capture order. The API returns
// ordered, eligible records, including any saved manual insertions.
export function orderSelection(ids: readonly number[], available: readonly { id: number }[]) {
  const rank = new Map(available.map((item, index) => [item.id, index]))
  return [...ids].sort((a, b) => (rank.get(a) ?? Infinity) - (rank.get(b) ?? Infinity))
}

export function chronologicalIds(rows: readonly { id: number; completed_at?: unknown }[]) {
  const time = (value: unknown) => typeof value === 'string' ? Date.parse(value) : NaN
  return [...rows].sort((a, b) => time(a.completed_at) - time(b.completed_at) || a.id - b.id).map(item => item.id)
}

export function insertSample(ids: readonly number[], source: number, target: number, after: boolean) {
  if (source === target || !ids.includes(source) || !ids.includes(target)) return null
  const next = ids.filter(id => id !== source)
  next.splice(next.indexOf(target) + Number(after), 0, source)
  return next.some((id, index) => ids[index] !== id) ? next : null
}
