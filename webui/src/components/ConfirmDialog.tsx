import { useEffect, useId, useRef } from 'react'
import type { ReactNode } from 'react'
import { Icon } from './Icon'

interface ConfirmDialogProps {
  open: boolean
  title: string
  subtitle?: string
  maxWidth?: number
  onClose: () => void
  headerExtra?: ReactNode
  footer?: ReactNode
  variant?: 'modal' | 'sheet'
  closeOnBackdrop?: boolean
  children: ReactNode
}

export function ConfirmDialog({
  open,
  title,
  subtitle,
  maxWidth = 920,
  onClose,
  headerExtra,
  footer,
  variant = 'modal',
  closeOnBackdrop = true,
  children,
}: ConfirmDialogProps) {
  const titleId = useId()
  const panelRef = useRef<HTMLDivElement | null>(null)
  const lastFocusedRef = useRef<HTMLElement | null>(null)

  useEffect(() => {
    if (!open) return
    lastFocusedRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const focusTimer = window.setTimeout(() => {
      const panel = panelRef.current
      if (!panel) return
      const focusable = panel.querySelector<HTMLElement>(
        'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      )
      ;(focusable || panel).focus()
    }, 0)

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        onClose()
        return
      }
      if (e.key === 'Tab' && panelRef.current) {
        const items = Array.from(
          panelRef.current.querySelectorAll<HTMLElement>(
            'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
          ),
        ).filter((el) => el.offsetParent !== null)
        if (items.length === 0) return
        const first = items[0]
        const last = items[items.length - 1]
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault()
          last.focus()
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault()
          first.focus()
        }
      }
    }

    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKeyDown, true)

    return () => {
      window.clearTimeout(focusTimer)
      document.removeEventListener('keydown', onKeyDown, true)
      document.body.style.overflow = prevOverflow
      if (lastFocusedRef.current && document.contains(lastFocusedRef.current)) {
        lastFocusedRef.current.focus()
      }
    }
  }, [onClose, open])

  if (!open) return null

  return (
    <div
      className={variant === 'sheet' ? 'dialog-backdrop dialog-backdrop--sheet' : 'dialog-backdrop'}
      onClick={closeOnBackdrop ? onClose : undefined}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className={variant === 'sheet' ? 'dialog-panel dialog-panel--sheet card' : 'dialog-panel card'}
        style={variant === 'modal' ? { width: `min(${maxWidth}px, 100%)` } : undefined}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="dialog-panel__head">
          <div style={{ minWidth: 0, flex: 1 }}>
            <h2 id={titleId} className="dialog-panel__title">{title}</h2>
            {subtitle && <p className="dialog-panel__subtitle">{subtitle}</p>}
          </div>
          {headerExtra}
          <button
            type="button"
            className="btn btn--ghost btn--sm dialog-panel__close"
            onClick={onClose}
            aria-label="关闭弹窗"
          >
            <Icon name="x" size={16} />
          </button>
        </div>
        <div className="dialog-panel__body">{children}</div>
        {footer && <div className="dialog-panel__foot">{footer}</div>}
      </div>
    </div>
  )
}
