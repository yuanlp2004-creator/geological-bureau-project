import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { StepForward } from 'lucide-react'
import { SpectroscopyIcon } from '../../components/SpectroscopyIcon'
import { SpectroscopyToolButton } from '../../components/SpectroscopyToolButton'
import { useButtonShortcuts } from '../../components/useButtonShortcuts'
import { ContextMenu, useContextMenu } from '../../components/ContextMenu'
import { CaptureLineBar } from './CaptureLineBar'
import { LegacyDeskDock } from './legacyDesk'
import { capturePhaseTiming, remainingPhaseLabel, resolveSpectroscopyStatus, type SpectroscopyStatusInput } from './spectroscopyStatus'

type Command = { run: () => unknown; enabled: boolean; disabledReason?: string }
type Props = SpectroscopyStatusInput & {
  className: string; name?: string
  start: Command; preheat: Command; pause: Command; resume: Command; stop: Command & { required?: boolean; unconfirmed?: boolean }
  finish?: Command & { showInToolbar?: boolean }
  records?: ReactNode; leadingActions?: ReactNode; lineBar?: ReactNode; topActions?: ReactNode; inputToolbar?: ReactNode; sampleInput?: ReactNode
  leadingLabel?: string; recordTitle?: string; recordChoices?: { value: string; name: string; disabled?: boolean }[]
  recordValue?: string; onRecordChoose?: (value: string) => void; recordDisabled?: boolean; repeats?: number
  viewLabel?: string; progress: { label: string; value: ReactNode; title?: string; current?: number; maximum?: number }[]
  timingTask?: Parameters<typeof capturePhaseTiming>[0] | null
  ccd: number; ccdIndices: number[]; onCcdChange: (ccd: number) => void; hash?: string
  children: (detailDock: HTMLElement | null) => ReactNode
  bandTitle?: string; showRepeats?: boolean
  showSimulationTransport?: boolean; commandShortcuts?: boolean; sampleReady?: boolean
  context?: ReactNode; turnPages?: ReactNode; singleTurn?: Command; monitoring?: ReactNode
}

const commandIcons = {
  start: 'capture',
  preheat: 'preheat',
  stop: 'stop',
  finish: 'finish'
} as const

const commandShortcuts = { start: 'Alt+I', preheat: 'Alt+B', stop: 'Alt+S', finish: 'Alt+O' } as const

function PhaseRemaining({ timing }: { timing: NonNullable<ReturnType<typeof capturePhaseTiming>> }) {
  const [elapsed, setElapsed] = useState(0)
  useEffect(() => {
    const start = performance.now()
    const interval = window.setInterval(() => {
      const seconds = Math.floor((performance.now() - start + 50) / 1000)
      setElapsed(seconds)
      if (seconds >= timing.cycle) window.clearInterval(interval)
    }, 1000)
    return () => window.clearInterval(interval)
  }, [timing.cycle])
  return <span title="按当前转角、本轮当前阶段的剩余帧数和采样周期估算，不含传输等待时间">{remainingPhaseLabel(timing, elapsed)}</span>
}

/** Keep the legacy operation order inside the modern application shell. */
export function SpectroscopyConsole(props: Props) {
  const [leftOpen, setLeftOpen] = useState(true)
  const [rightExpanded, setRightExpanded] = useState(true)
  const [detailDock, setDetailDock] = useState<HTMLElement | null>(null)
  const menu = useContextMenu<'caption' | 'capture'>()
  const [captureLocked, setCaptureLocked] = useState(false)
  const captureButton = useRef<HTMLButtonElement>(null)
  const commandGroup = useRef<HTMLDivElement>(null)
  // The completed task still owns the saved plot and its raw status. The
  // caption describes the pending sample that will be measured on the next click.
  const resolved = resolveSpectroscopyStatus(props.sampleReady && !props.positioning
    ? { status: 'ready_to_capture' } : props)
  const timing = props.timingTask && capturePhaseTiming(props.timingTask, resolved.key)
  const running = Boolean(props.status && ['countdown', 'pre_excitation', 'burn', 'dark', 'paused', 'stopping'].includes(props.status))
  const keepControls = running || resolved.key === 'positioning' || props.status === 'between_repeats'
    || props.stop.enabled || Boolean(props.stop.required)
  const rightOpen = rightExpanded || keepControls
  useLayoutEffect(() => {
    if (props.commandShortcuts && (props.sampleReady || props.status === 'between_repeats')) {
      setLeftOpen(true)
      setRightExpanded(true)
    }
  }, [props.commandShortcuts, props.sampleReady, props.status])
  const shortcutsActive = Boolean(props.commandShortcuts && rightOpen && !menu.target)
  useButtonShortcuts(commandGroup, shortcutsActive)
  useLayoutEffect(() => {
    const group = commandGroup.current
    const viewport = group?.closest('.page-scroll-region')
    if (!props.commandShortcuts || !rightOpen || !group || !viewport) return
    // The message pane can take up half the window. Reveal the controls only
    // when their area changes, without stealing focus or overriding manual scrolling.
    const observer = new ResizeObserver(() => {
      if (!group.getClientRects().length || document.querySelector('dialog[open], [aria-modal="true"]')) return
      const buttons = group.getBoundingClientRect()
      const visible = viewport.getBoundingClientRect()
      if (buttons.bottom > visible.bottom || buttons.top < visible.top) {
        group.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
      }
    })
    observer.observe(viewport)
    observer.observe(group)
    return () => observer.disconnect()
  }, [props.commandShortcuts, rightOpen, keepControls])
  useEffect(() => {
    if (captureLocked && props.start.enabled && shortcutsActive && document.activeElement === document.body
      && !document.querySelector('dialog[open], [aria-modal="true"]')) {
      captureButton.current?.focus({ preventScroll: true })
    }
  }, [captureLocked, props.start.enabled, shortcutsActive])
  const paused = props.status === 'paused'
  const transport = paused ? props.resume : props.pause
  const canUseRightDock = rightOpen && !keepControls
  const finish = props.finish ?? { run: () => {}, enabled: false }
  const finishHint = finish.enabled ? '返回任务列表' : '请完成或停止摄谱后返回任务列表'
  const label = props.bandTitle ?? (props.recordTitle === '色散谱带名' ? '色散数据' : props.recordTitle === '蒸发谱带名' ? '蒸发数据' : '样品')
  const command = (text: string, value: Command, kind: keyof typeof commandIcons | 'single-turn') => {
    const lockable = kind === 'start' && props.showRepeats !== false
    const shortcut = shortcutsActive && kind !== 'single-turn' ? commandShortcuts[kind] : undefined
    const description = !value.enabled && value.disabledReason ? value.disabledReason :
      lockable && captureLocked ? '已锁定键盘焦点，按 Esc 解除锁定'
        : kind === 'finish' ? finishHint : undefined
    return <button type="button" ref={lockable ? captureButton : undefined} aria-label={text}
      data-command={kind} aria-keyshortcuts={shortcut}
      aria-description={description}
      onContextMenu={lockable ? event => menu.open(event, 'capture') : undefined}
      onKeyDown={event => {
        if (lockable && event.key === 'Escape') setCaptureLocked(false)
        if (event.repeat && (event.key === 'Enter' || event.key === ' ')) event.preventDefault()
      }}
      title={description && kind !== 'finish' ? `${text}\n${description}` : text}
      disabled={!value.enabled || (props.stop.unconfirmed && kind !== 'stop')} onClick={event => {
        if (event.currentTarget.closest('[hidden], [inert], [aria-hidden="true"]')) return
        menu.close(); void value.run()
      }}>
      {kind === 'single-turn' ? <StepForward className="capture-command-icon" size={16} strokeWidth={1.75} aria-hidden="true" />
        : <SpectroscopyIcon name={commandIcons[kind]} />}<span>{text}</span>
    </button>
  }
  const toolbar = <div className="legacy-main-toolbar" role="toolbar" aria-label="摄谱谱线操作栏">
      {props.leadingActions && <div className="legacy-leading-actions" role="group" aria-label={props.leadingLabel ?? '谱线增删'}>{props.leadingActions}</div>}
      {props.lineBar ?? <CaptureLineBar />}
      <div className="legacy-main-actions" role="group" aria-label="工作台操作">
        {props.topActions}
        {rightOpen && finish.showInToolbar && <>
          <span className="legacy-tool-separator" aria-hidden="true" />
          <SpectroscopyToolButton icon="close" label="关闭窗口" aria-description={finishHint}
            disabled={!finish.enabled} onClick={() => void finish.run()} />
        </>}
        {!rightOpen && <button className="secondary-button" type="button" disabled={!finish.enabled}
          onClick={() => void finish.run()}>返回任务列表</button>}
      </div>
    </div>
  return <section className={`spectroscopy-console legacy-capture-desk ${props.className} ${!leftOpen ? 'left-closed' : ''} ${!rightOpen ? 'right-closed' : ''}`}
    data-testid="spectroscopy-console" data-status={props.status} data-capture-status={resolved.key} aria-label="摄谱激发工作台">
    <header className="legacy-window-caption" data-capture-status={resolved.key} data-status-tone={resolved.tone}
      tabIndex={0} title="右键或Shift+F10恢复停靠面板"
      onContextMenu={event => menu.open(event, 'caption')}
      onKeyDown={event => { if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) menu.open(event, 'caption') }}>
      <div className="capture-task-caption"><span>{label}</span><strong title={props.name}>{props.name}</strong></div>
      <span className="capture-caption-status state-chip" data-capture-status={resolved.key} data-tone={resolved.tone}
        title={resolved.detail || resolved.label}>{resolved.label}</span>
      {props.turnPages}
      {(!leftOpen || !rightOpen) && <button type="button" className="capture-restore-panels" onClick={() => { setLeftOpen(true); setRightExpanded(true) }}>恢复面板</button>}
    </header>
    {toolbar}
    {props.stop.unconfirmed
      ? <div className="capture-monitoring" data-monitoring-state="failed" role="alert">仪器停止未确认，请检查仪器并重试“停止摄谱”。</div>
      : props.status === 'failed' && props.failureReason
      ? <div className="capture-monitoring" data-monitoring-state="failed" role="alert">{props.failureReason}</div>
      : props.monitoring}
    <div className="legacy-dock-body">
      <div className="legacy-record-dock" hidden={!leftOpen}>
        <LegacyDeskDock.Provider value={{ closeRecords: () => setLeftOpen(false) }}>{props.records}</LegacyDeskDock.Provider>
      </div>
      <div className="spectroscopy-view" aria-label="实时谱图工作区"><div className="spectroscopy-spectrum">
        {props.children(canUseRightDock ? detailDock : null)}
      </div></div>
      <aside className="spectroscopy-operator spectrum-point-rail" ref={setDetailDock} hidden={!rightOpen} aria-label="摄谱输入与控制">
        <header className="legacy-dock-caption"><h2>摄谱窗口</h2><button type="button" className="legacy-dock-close" aria-label="隐藏摄谱窗口"
          disabled={keepControls} title={keepControls ? '摄谱或停机处理期间不能隐藏窗口' : undefined} onClick={() => setRightExpanded(false)}>×</button></header>
        {props.inputToolbar && <div className="spectroscopy-input-toolbar" aria-label="样号输入工具">{props.inputToolbar}</div>}
        <fieldset className="spectroscopy-sample-input" data-repeats={props.showRepeats !== false}><legend>样号输入</legend>
          {props.sampleInput ?? <>
            <label><span>{props.recordTitle ?? '谱带名称'}:</span>{props.showRepeats === false
              ? <input aria-label={props.recordTitle ?? '谱带名称'} readOnly title="本次摄谱的谱带名称"
                value={props.recordChoices?.find(choice => choice.value === props.recordValue)?.name ?? props.name ?? ''} />
              : <select aria-label={props.recordTitle ?? '谱带名称'} value={props.recordValue ?? ''}
              disabled={props.recordDisabled || !props.recordChoices?.length} onChange={event => props.onRecordChoose?.(event.target.value)}>
              {props.recordChoices?.map(choice => <option key={choice.value} value={choice.value} disabled={choice.disabled}>{choice.name}</option>)}
            </select>}</label>
            {props.showRepeats !== false && <label><span>重复摄谱:</span><input aria-label="重复摄谱" readOnly value={props.repeats ?? 1} /></label>}
          </>}
        </fieldset>
        <fieldset className="spectroscopy-command-area"><legend>激发控制</legend>
          {(props.context || props.showSimulationTransport) && <div className="capture-context" role="group" aria-label="摄谱记录与状态">
            {props.context}
            {props.showSimulationTransport && <SpectroscopyToolButton icon={paused ? 'measure' : 'pause'} label={paused ? '继续摄谱' : '暂停摄谱'}
              disabled={!transport.enabled} onClick={() => void transport.run()} />}
          </div>}
          {running && <output className="legacy-running-state" role="status">{resolved.label} {props.progress[0]?.value}
            {timing && <> · <PhaseRemaining key={timing.key} timing={timing} /></>}</output>}
          <div className="spectroscopy-controls" ref={commandGroup} data-single-turn={Boolean(props.singleTurn)} aria-label="摄谱控制">
            {command('试样摄谱', props.start, 'start')}{props.singleTurn && command('仅摄本转角', props.singleTurn, 'single-turn')}
            {command('预热摄谱', props.preheat, 'preheat')}
            {command('停止摄谱', props.stop, 'stop')}{command('结束', finish, 'finish')}
          </div>
        </fieldset>
      </aside>
    </div>
    {menu.target && <ContextMenu target={menu.target} close={menu.close} label={menu.target.data === 'caption' ? '工作台菜单' : '摄谱按钮菜单'}
      groups={menu.target.data === 'caption' ? [[
        { label: '恢复样品表与摄谱窗口', run: () => { setLeftOpen(true); setRightExpanded(true) } },
      ]] : [[{ label: captureLocked ? '解除锁定' : '锁定按钮', run: () => setCaptureLocked(value => !value) }]]} />}
  </section>
}
