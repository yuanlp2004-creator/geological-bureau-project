import { useRef, useState } from 'react'
import type { CaptureScale, CaptureZoom } from './captureZoom'
import type { lineMagnification } from './spectrumZoom'

export function useFixedSpectrumView(initialDetails = false) {
  const [enabled, setEnabled] = useState(true)
  const [showDetails, setShowDetails] = useState(initialDetails)
  const lastRange = useRef<{
    scope: string; xMin: number; xMax: number; capture?: CaptureZoom
    record?: string; zoom: ReturnType<typeof lineMagnification>; scale: CaptureScale | null
  } | null>(null)
  return { enabled, lastRange, toggle: () => setEnabled(value => !value), showDetails, setShowDetails }
}

export type FixedSpectrumView = ReturnType<typeof useFixedSpectrumView>
