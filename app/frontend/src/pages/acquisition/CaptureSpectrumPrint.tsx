import { useEffect, useRef, useState } from 'react'
import { Download, Printer } from 'lucide-react'
import { api, saveFile, type PrinterOption } from '../../api'
import type { SpectrumPrintOptions } from '../../api/spectrumViewer'
import { ViewerDialog } from '../spectra/ViewerDialog'
import './capture-spectrum-print.css'

type Props = {
  token: string
  name: string
  render: (options: SpectrumPrintOptions) => Promise<Blob>
  onClose: () => void
  onToast: (message: string) => void
}

export function CaptureSpectrumPrint({ token, name, render, onClose, onToast }: Props) {
  const [options, setOptions] = useState<SpectrumPrintOptions>({
    print_scope: 'visible', print_layers: ['grayscale', 'curve'], print_scale: 'fit_long', paper: 'A4',
  })
  const [printers, setPrinters] = useState<PrinterOption[]>()
  const [printer, setPrinter] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const mounted = useRef(false)
  const submitting = useRef(false)
  useEffect(() => {
    mounted.current = true
    let live = true
    void api.reportPrinters(token).then(({ printers: rows }) => {
      if (!live) return
      setPrinters(rows)
      setPrinter((rows.find(item => item.default) ?? rows[0])?.name ?? '')
    }).catch(() => { if (live) { setPrinters([]); setError('无法读取系统打印机，仍可保存 PDF') } })
    return () => { live = false; mounted.current = false }
  }, [token])

  const send = async (print: boolean) => {
    if (submitting.current || (print && !printer)) return
    submitting.current = true
    setBusy(true)
    setError('')
    try {
      const blob = await render(print ? { ...options, printer_name: printer } : options)
      if (!mounted.current) return
      if (print) {
        if (blob.size) throw new Error('未收到打印队列确认，请核对后端版本')
        onToast(`打印任务已提交到 Windows 队列 · ${printer}`)
      } else {
        const path = await saveFile(blob, name.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_') + '.pdf', () => mounted.current)
        if (!mounted.current || !path) return
        onToast(`谱图 PDF 已保存 · ${path}`)
      }
      onClose()
    } catch (failure) {
      if (mounted.current) setError(failure instanceof Error ? failure.message : '谱图输出失败')
    } finally {
      submitting.current = false
      if (mounted.current) setBusy(false)
    }
  }
  return <ViewerDialog title="打印 CCD 图像" onClose={onClose} closeDisabled={busy}>
    <div className="capture-spectrum-print" aria-busy={busy}>
      <p title={name}>{name}</p>
      <div className="viewer-dialog-fields">
        <label>打印范围<select aria-label="打印范围" disabled={busy} value={options.print_scope}
          onChange={e => setOptions({ ...options, print_scope: e.target.value as SpectrumPrintOptions['print_scope'] })}>
          <option value="visible">当前图像</option><option value="ccd">当前 CCD 全幅</option>
        </select></label>
        <label>打印内容<select aria-label="打印内容" disabled={busy} value={options.print_layers.join(',')}
          onChange={e => setOptions({ ...options, print_layers: e.target.value.split(',') as SpectrumPrintOptions['print_layers'] })}>
          <option value="grayscale,curve">灰度与峰形</option><option value="grayscale">灰度谱带</option><option value="curve">峰形</option>
        </select></label>
        <label>打印比例<select aria-label="打印比例" disabled={busy} value={options.print_scale}
          onChange={e => setOptions({ ...options, print_scale: e.target.value as SpectrumPrintOptions['print_scale'] })}>
          <option value="fit_long">适合纸张长边</option><option value="fit_short">适合纸张短边</option><option value="ccd_10x">十倍 CCD</option>
        </select></label>
        <label>纸型<select aria-label="纸型" disabled={busy} value={options.paper}
          onChange={e => setOptions({ ...options, paper: e.target.value as SpectrumPrintOptions['paper'] })}>
          <option>A4</option><option>A3</option><option>Letter</option>
        </select></label>
        <label>Windows 打印机<select aria-label="Windows 打印机" value={printer} disabled={busy || !printers?.length} onChange={e => setPrinter(e.target.value)}>
          {!printers?.length && <option value="">{printers ? '未检测到系统打印机' : '正在读取打印机…'}</option>}
          {printers?.map(item => <option key={item.name} value={item.name}>{item.display_name}</option>)}
        </select></label>
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="viewer-dialog-actions">
        <button type="button" className="secondary-button" disabled={busy} onClick={() => void send(false)}><Download size={15} />保存 PDF</button>
        <button type="button" className="secondary-button" disabled={busy} onClick={onClose}>取消</button>
        <button type="button" className="primary-button" disabled={busy || !printer} onClick={() => void send(true)}><Printer size={15} />打印</button>
      </div>
    </div>
  </ViewerDialog>
}
