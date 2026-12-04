/**
 * Squircle corners (continuous curvature, like iOS).
 *
 * Native path: where `CSS.supports('corner-shape', 'squircle')` is true, a
 * <Squircle> is one element with `border-radius` + `corner-shape: squircle`
 * (global.css). Border, box-shadow and backdrop-filter follow the shape.
 *
 * Fallback path (Safari, Firefox, older Chromium): a ResizeObserver tracks the
 * element's size and writes `clip-path: path(...)` with a smoothed-corner
 * superellipse-style path (path.ts, the iOS/Figma construction, smoothing 0.6).
 * clip-path also clips box-shadow and borders, and a `filter` on an ancestor
 * would break the child's backdrop-filter, so the fallback renders sibling
 * layers inside a grid wrapper instead of putting everything on one element:
 *
 *   <div.sq-outer>             layout box (className goes here)
 *     <div.sq-shadow/>         box-shadow, underneath, nearly the same shape
 *     <div.sq-surface/>        clip-path, background, backdrop-filter, content
 *     <svg.sq-stroke/>         hairline border: the same path, 1px, on top
 *   </div>
 *
 * `className` is for layout (position, size, margins) and `surfaceClassName`
 * for the look and inner layout (padding, flex). In native mode both land on
 * the same element, so keep them from conflicting.
 *
 * `flat` skips border and shadow (used for chat bubbles): one element with
 * only the clip-path.
 *
 * Add `?squircle=fallback` to the URL to force the fallback for testing.
 * Small controls (buttons, chips) just use `class="sq"`, which sets
 * `corner-shape: squircle` where supported and stays a plain rounded corner
 * elsewhere; at 8-14px the difference is not visible.
 */
import {
  useLayoutEffect,
  useRef,
  useState,
  type ComponentType,
  type HTMLAttributes,
  type Ref,
} from 'react'
import { squirclePath } from './path'

const SMOOTHING = 0.6

function detectNative(): boolean {
  if (typeof CSS === 'undefined' || typeof CSS.supports !== 'function') return false
  if (new URLSearchParams(location.search).get('squircle') === 'fallback') return false
  return CSS.supports('corner-shape', 'squircle')
}

export const nativeSquircle: boolean = detectNative()

document.documentElement.dataset.squircle = nativeSquircle ? 'native' : 'fallback'

interface Paths {
  clip: string
  stroke: string
}

function useSquirclePaths(radius: number, withStroke: boolean) {
  const ref = useRef<HTMLElement | null>(null)
  const [stroke, setStroke] = useState('')

  useLayoutEffect(() => {
    const el = ref.current
    if (!el || nativeSquircle) return
    const apply = (w: number, h: number) => {
      const paths: Paths = {
        clip: squirclePath(w, h, radius, SMOOTHING),
        stroke: withStroke ? squirclePath(w - 1, h - 1, radius - 0.5, SMOOTHING) : '',
      }
      el.style.clipPath = paths.clip ? `path('${paths.clip}')` : ''
      setStroke(paths.stroke)
    }
    apply(el.offsetWidth, el.offsetHeight)
    const observer = new ResizeObserver((entries) => {
      const box = entries[0]?.borderBoxSize[0]
      if (box) apply(box.inlineSize, box.blockSize)
    })
    observer.observe(el)
    return () => {
      observer.disconnect()
      el.style.clipPath = ''
    }
  }, [radius, withStroke])

  return { ref, stroke }
}

interface SquircleProps extends HTMLAttributes<HTMLElement> {
  as?: 'div' | 'section' | 'aside' | 'header' | 'main' | 'form' | 'article' | 'nav' | 'ul'
  radius: number
  /** Layout class (outer wrapper in fallback mode). */
  className?: string
  /** Look and inner layout class (the clipped surface). */
  surfaceClassName?: string
  /** No border or shadow, no wrapper. */
  flat?: boolean
}

export function Squircle({
  as = 'div',
  radius,
  className,
  surfaceClassName,
  flat = false,
  style,
  children,
  ...rest
}: SquircleProps) {
  const { ref, stroke } = useSquirclePaths(radius, !flat)
  // `as` is always an intrinsic element tag; give it one common prop type.
  const Tag = as as unknown as ComponentType<HTMLAttributes<HTMLElement> & { ref?: Ref<HTMLElement> }>
  const radiusStyle = { ...style, '--sq-r': `${radius}px` }

  if (nativeSquircle) {
    const cls = ['sq', 'sq-surface', flat ? 'sq-flat' : 'sq-framed', className, surfaceClassName]
    return (
      <Tag {...rest} ref={ref} className={cls.filter(Boolean).join(' ')} style={radiusStyle}>
        {children}
      </Tag>
    )
  }

  if (flat) {
    const cls = ['sq-surface', 'sq-flat', className, surfaceClassName]
    return (
      <Tag {...rest} ref={ref} className={cls.filter(Boolean).join(' ')} style={radiusStyle}>
        {children}
      </Tag>
    )
  }

  return (
    <div className={['sq-outer', className].filter(Boolean).join(' ')} style={radiusStyle}>
      <div className="sq-shadow" aria-hidden="true" />
      <Tag
        {...rest}
        ref={ref}
        className={['sq-surface', 'sq-framed', surfaceClassName].filter(Boolean).join(' ')}
      >
        {children}
      </Tag>
      {stroke ? (
        <svg className="sq-stroke" aria-hidden="true" focusable="false">
          <path d={stroke} transform="translate(0.5 0.5)" />
        </svg>
      ) : null}
    </div>
  )
}
