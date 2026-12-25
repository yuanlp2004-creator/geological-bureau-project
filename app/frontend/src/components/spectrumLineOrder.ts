type ObservationLine = {
  wavelength_nm: number
  line_type?: string | null
  reference_baseline?: boolean
}

function group(line: ObservationLine) {
  return line.reference_baseline ? 0 : line.line_type === 'baseline' ? 1 : 2
}

// Order only the list shown to the operator. Equal wavelengths retain method order.
export function displayLines<T extends ObservationLine>(lines: readonly T[]): T[] {
  return [...lines].sort((a, b) => group(a) - group(b) || a.wavelength_nm - b.wavelength_nm)
}
