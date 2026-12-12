import { feedbackError } from './feedback.ts'

type PageActionState = {
  setBusy?: (busy: boolean) => void
  isCurrent?: () => boolean
  reportError?: (error: unknown, fallback: string) => void
}

// Apply the result and release busy state in the same continuation as the request.
export async function runPageAction<T>(
  showError: (message: string) => void,
  fallback: string,
  request: () => T | Promise<T>,
  apply?: (result: T) => void,
  { setBusy, isCurrent, reportError }: PageActionState = {},
) {
  setBusy?.(true)
  try {
    const result = await request()
    if (!isCurrent || isCurrent()) apply?.(result)
  } catch (error) {
    if (!isCurrent || isCurrent()) {
      if (reportError) reportError(error, fallback)
      else showError(feedbackError(error, fallback))
    }
  } finally {
    if (setBusy && (!isCurrent || isCurrent())) setBusy(false)
  }
}
