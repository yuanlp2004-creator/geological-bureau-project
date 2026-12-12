import { useCallback, useId, useState } from 'react'
import { AlertTriangle, X } from 'lucide-react'
import { ApiError } from '../api/client'
import { feedbackError, feedbackMessage } from '../layout/feedback'

type Failure = { message: string; fields: readonly string[] }
type ErrorFields = Readonly<Record<string, string | readonly string[]>>

const requestMessages: Readonly<Record<string, string>> = {
  missing: '请填写必填项',
  string_too_short: '输入内容太短',
  string_too_long: '输入内容太长',
  too_short: '选择或填写的项目太少',
  too_long: '选择或填写的项目太多',
  greater_than: '数值低于允许范围',
  greater_than_equal: '数值低于允许范围',
  less_than: '数值超出允许范围',
  less_than_equal: '数值超出允许范围',
  int_parsing: '请输入整数',
  int_from_float: '请输入整数',
  float_parsing: '请输入有效数字',
  finite_number: '请输入有限数字',
  literal_error: '请选择有效选项',
}

export function useFormFeedback() {
  const id = useId()
  const [failure, setFailure] = useState<Failure | null>(null)
  const clear = useCallback(() => setFailure(null), [])
  const show = useCallback((message: string, fields: readonly string[] = []) => setFailure({ message: feedbackMessage(message), fields }), [])
  const report = useCallback((error: unknown, fallback: string, mapping?: ErrorFields) => {
    const issues = error instanceof ApiError ? error.fieldIssues : []
    const mapped = error instanceof ApiError ? mapping?.[error.code ?? error.message] : undefined
    const fields = issues.length ? issues.map(issue => issue.field)
      : typeof mapped === 'string' ? [mapped] : Array.isArray(mapped) ? mapped : []
    const schemaMessage = error instanceof ApiError && error.code === 'request_validation_failed'
      ? requestMessages[issues[0]?.code ?? ''] : undefined
    show(issues[0]?.message || (typeof schemaMessage === 'string' ? schemaMessage : feedbackError(error, fallback)), fields)
  }, [show])
  const field = (...names: string[]) => {
    const invalid = failure?.fields.some(path => names.some(name => path === name || path.startsWith(`${name}.`)))
    return {
      'aria-invalid': invalid || undefined,
      'aria-describedby': invalid ? id : undefined,
      'data-form-error': invalid || undefined,
    }
  }
  return { id, failure, field, clear, show, report }
}

export type FeedbackField = ReturnType<typeof useFormFeedback>['field']

export function FormFeedback({ feedback, className }: { feedback: ReturnType<typeof useFormFeedback>; className?: string }) {
  const { id, failure, clear } = feedback
  if (!failure) return null
  return <div className={['auth-error form-feedback', className].filter(Boolean).join(' ')}>
    <AlertTriangle size={15} aria-hidden="true" />
    <span id={id} role="alert">{failure.message}</span>
    <button type="button" className="form-feedback-close" aria-label="关闭错误提示" onClick={clear}><X size={12} aria-hidden="true" /></button>
  </div>
}
