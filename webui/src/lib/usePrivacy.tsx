import { createContext, useCallback, useContext, useMemo, useState } from 'react'
import type { ReactNode } from 'react'

export const PRIVACY_STORAGE_KEY = 'peach_privacy_mode'
export const MASK_TEXT = '••••/••••'

function readInitialPrivacy(): boolean {
  try {
    return window.localStorage.getItem(PRIVACY_STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

interface PrivacyContextValue {
  privacyMode: boolean
  setPrivacyMode: (next: boolean) => void
  togglePrivacy: () => void
}

const PrivacyContext = createContext<PrivacyContextValue | null>(null)

export function PrivacyProvider({ children }: { children: ReactNode }) {
  const [privacyMode, setPrivacyState] = useState<boolean>(readInitialPrivacy)

  const setPrivacyMode = useCallback((next: boolean) => {
    setPrivacyState(next)
    try {
      window.localStorage.setItem(PRIVACY_STORAGE_KEY, String(next))
    } catch {
      // 忽略受限存储异常
    }
  }, [])

  const togglePrivacy = useCallback(() => {
    setPrivacyState((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(PRIVACY_STORAGE_KEY, String(next))
      } catch {
        // 忽略受限存储异常
      }
      return next
    })
  }, [])

  const value = useMemo<PrivacyContextValue>(
    () => ({ privacyMode, setPrivacyMode, togglePrivacy }),
    [privacyMode, setPrivacyMode, togglePrivacy],
  )

  return <PrivacyContext.Provider value={value}>{children}</PrivacyContext.Provider>
}

export function usePrivacy(): PrivacyContextValue {
  const ctx = useContext(PrivacyContext)
  if (!ctx) {
    throw new Error('usePrivacy must be used within PrivacyProvider')
  }
  return ctx
}

export function maskIfPrivate(value: string, privacyMode: boolean, fallback = MASK_TEXT): string {
  return privacyMode ? fallback : value
}
