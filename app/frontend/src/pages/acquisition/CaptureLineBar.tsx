import { useState, type ReactNode, type RefObject } from 'react'

export type CaptureLineChoice = { id: string; label: string; wavelength: number; exposure?: string }
export function CaptureLineBar({ lineSelector, lines = [], value = '', choose, disabled = false, unavailable = '当前没有可选择的谱线', defaultExposure = '', exposureInput, exposureDisabled = disabled, locate, coordinateOnly = false }:
  { lineSelector?: RefObject<HTMLSelectElement | null>; lines?: CaptureLineChoice[]; value?: string; choose?: (id: string) => void; disabled?: boolean; unavailable?: string; defaultExposure?: string; exposureInput?: ReactNode; exposureDisabled?: boolean; locate?: (value:string)=>void; coordinateOnly?: boolean }) {
  const [coordinate,setCoordinate]=useState('')
  const line = lines.find(item => item.id === value)
  const location = coordinateOnly ? 'CCD,点位' : '波长或 CCD,点位'
  return <div className="spectroscopy-line-bar" aria-label="谱线与曝光区间">
    <label><span>选择谱线:</span><select ref={lineSelector} aria-label="选择谱线" value={value} disabled={disabled || !lines.length} title={!lines.length ? unavailable : '查看当前任务谱线'}
      onChange={event => choose?.(event.target.value)}>
      {lines.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      <option value="" aria-label="取消选择" />
    </select></label>
    <label><span>定位谱线:</span><input aria-label="定位谱线" title={locate ? `输入${location}（1起），按回车定位` : '当前谱线波长（nm），只读观察'} readOnly={!locate}
      data-observation-input={locate ? 'true' : undefined}
      disabled={disabled} value={locate ? coordinate : line?.wavelength || ''} placeholder={locate ? location : undefined}
      onChange={event => setCoordinate(event.target.value)} onKeyDown={event => {
        if (!locate || event.nativeEvent.isComposing) return
        if (event.key === 'Enter') { event.preventDefault(); locate(coordinate) }
        if (event.key === 'Escape') { event.preventDefault(); setCoordinate('') }
      }} /></label>
    <label><span>曝光区间:</span>{exposureInput ?? <input aria-label="曝光区间"
      title={exposureDisabled ? '当前视图没有可编辑的分时区间' : '当前任务方法版本规定的帧区间'}
      disabled={exposureDisabled} readOnly value={line?.exposure ?? defaultExposure} />}</label>
  </div>
}
