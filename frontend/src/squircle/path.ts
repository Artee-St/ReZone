/**
 * Continuous-curvature rounded rectangle as an SVG path string (px units).
 *
 * This is the "smoothed corner" construction used by iOS and popularised by
 * Figma (corner smoothing 60% matches iOS). Each corner is a circular arc
 * flanked by two cubic Beziers that ease the curvature in and out, so the
 * edge flows into the corner instead of switching abruptly from straight to
 * curved. The corner therefore reaches `(1 + smoothing) * radius` along each
 * edge. When the box is too small for that, smoothing is reduced first and
 * the radius is only clamped at half the shorter side (a capsule).
 */

interface Corner {
  radius: number
  a: number
  b: number
  c: number
  d: number
  p: number
  arc: number
}

const rad = (deg: number) => (deg * Math.PI) / 180
const r3 = (n: number) => Math.round(n * 1000) / 1000

function corner(radius: number, smoothing: number, budget: number): Corner {
  if (radius <= 0) return { radius: 0, a: 0, b: 0, c: 0, d: 0, p: 0, arc: 0 }

  let s = smoothing
  let p = (1 + s) * radius
  // Not enough room along the edge: give up smoothing before giving up radius.
  s = Math.max(0, Math.min(s, budget / radius - 1))
  p = Math.min(p, budget)

  const arcMeasure = 90 * (1 - s)
  const arc = Math.sin(rad(arcMeasure / 2)) * radius * Math.SQRT2
  const alpha = (90 - arcMeasure) / 2
  const p3p4 = radius * Math.tan(rad(alpha / 2))
  const beta = 45 * s
  const c = p3p4 * Math.cos(rad(beta))
  const d = c * Math.tan(rad(beta))
  const b = (p - arc - c - d) / 3
  const a = 2 * b
  return { radius, a, b, c, d, p, arc }
}

export function squirclePath(width: number, height: number, radius: number, smoothing = 0.6): string {
  if (width <= 0 || height <= 0) return ''
  const budget = Math.min(width, height) / 2
  const r = Math.max(0, Math.min(radius, budget))
  const k = corner(r, Math.max(0, Math.min(smoothing, 1)), budget)
  const { a, b, c, d, p, arc } = k
  const R = k.radius

  if (R === 0) return `M0 0H${width}V${height}H0Z`

  const f = (...n: number[]) => n.map(r3).join(' ')
  const arcTo = (x: number, y: number) => `a${f(R, R)} 0 0 1 ${f(x, y)}`

  return [
    `M${f(width - p, 0)}`,
    // top right
    `c${f(a, 0, a + b, 0, a + b + c, d)}`,
    arcTo(arc, arc),
    `c${f(d, c, d, b + c, d, a + b + c)}`,
    `L${f(width, height - p)}`,
    // bottom right
    `c${f(0, a, 0, a + b, -d, a + b + c)}`,
    arcTo(-arc, arc),
    `c${f(-c, d, -(b + c), d, -(a + b + c), d)}`,
    `L${f(p, height)}`,
    // bottom left
    `c${f(-a, 0, -(a + b), 0, -(a + b + c), -d)}`,
    arcTo(-arc, -arc),
    `c${f(-d, -c, -d, -(b + c), -d, -(a + b + c))}`,
    `L${f(0, p)}`,
    // top left
    `c${f(0, -a, 0, -(a + b), d, -(a + b + c))}`,
    arcTo(arc, -arc),
    `c${f(c, -d, b + c, -d, a + b + c, -d)}`,
    'Z',
  ].join('')
}
