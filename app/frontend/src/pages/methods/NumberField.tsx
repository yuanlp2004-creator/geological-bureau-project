import type { AriaAttributes, InputHTMLAttributes } from 'react'
import { NumericInput as EmptyableNumberInput } from '../../components/NumericInput'

export function NumberField({
  label,
  value,
  min,
  max,
  step = 1,
  disabled,
  onChange,
  ...validation
}: {
  label: string
  value: number
  min?: number
  max?: number
  step?: number | string
  disabled?: InputHTMLAttributes<HTMLInputElement>['disabled']
  onChange: (value: number) => void
  'data-line-field'?: string
  'aria-invalid'?: AriaAttributes['aria-invalid']
  'aria-describedby'?: string
}) {
  return (
    <label className="field">
      <span>{label}</span>
      <EmptyableNumberInput
        {...validation}
        value={value}
        min={min}
        max={max}
        step={step}
        disabled={disabled}
        onValueChange={onChange}
      />
    </label>
  )
}
