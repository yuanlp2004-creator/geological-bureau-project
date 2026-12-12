import { createContext } from 'react'

export const ScreenWidthContext = createContext<number | undefined>(undefined)

export function screenPixelWidth(fallback = 0): number {
  return Math.round(window.screen.width * window.devicePixelRatio) || fallback
}

export function physicalPointPixels(pointWidthUm: number | undefined, screenWidthMm: number | undefined, screenPixels: number): number {
  if (!pointWidthUm || !screenWidthMm || ![pointWidthUm, screenWidthMm, screenPixels].every(value => Number.isFinite(value) && value > 0)) return 0
  return pointWidthUm * screenPixels / (1000 * screenWidthMm)
}
