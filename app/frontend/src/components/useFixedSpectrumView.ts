import { useRef, useState } from 'react'
import type { CaptureZoom } from './captureZoom'

export function useFixedSpectrumView(initialDetails = false) {
  const [enabled, setEnabled] = useState(true)
  const [showDetails, setShowDetails] = useState(initialDetails)
  const lastRange = useRef<{ scope: string; xMin: number; xMax: number; capture?: CaptureZoom } | null>(null)
  return { enabled, lastRange, toggle: () => setEnabled(value => !value), showDetails, setShowDetails }
}

export type FixedSpectrumView = ReturnType<typeof useFixedSpectrumView>
