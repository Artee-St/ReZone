import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { usePrefersReducedMotion } from './useMediaQuery'

const NEAR_BOTTOM_PX = 56

export interface StickToBottom {
  ref: RefObject<HTMLDivElement | null>
  /** False once the user has scrolled away from the end. */
  atBottom: boolean
  onScroll: () => void
  scrollToBottom: (smooth?: boolean) => void
  /** Jump to the end on the next content change, even if scrolled up. */
  pin: () => void
}

/**
 * Keeps a scroll container glued to its end while content grows, unless the
 * user scrolled up. `contentKey` changes whenever content is added.
 * `resetKey` changes when the content is replaced (e.g. workspace switch).
 */
export function useStickToBottom(contentKey: unknown, resetKey: unknown): StickToBottom {
  const ref = useRef<HTMLDivElement | null>(null)
  const pinned = useRef(true)
  const animating = useRef(0)
  const [atBottom, setAtBottom] = useState(true)
  const reduced = usePrefersReducedMotion()

  const scrollToBottom = useCallback(
    (smooth = false) => {
      const el = ref.current
      if (!el) return
      const animate = smooth && !reduced
      pinned.current = true
      setAtBottom(true)
      if (animate) {
        window.clearTimeout(animating.current)
        animating.current = window.setTimeout(() => (animating.current = 0), 500)
      }
      el.scrollTo({ top: el.scrollHeight, behavior: animate ? 'smooth' : 'auto' })
    },
    [reduced],
  )

  const onScroll = useCallback(() => {
    const el = ref.current
    if (!el || animating.current) return
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX
    pinned.current = near
    setAtBottom(near)
  }, [])

  useLayoutEffect(() => {
    scrollToBottom(false)
  }, [resetKey, scrollToBottom])

  useLayoutEffect(() => {
    if (pinned.current) scrollToBottom(true)
    else {
      const el = ref.current
      if (el) setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX)
    }
  }, [contentKey, scrollToBottom])

  const pin = useCallback(() => {
    pinned.current = true
  }, [])

  return { ref, atBottom, onScroll, scrollToBottom, pin }
}
