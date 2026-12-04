import { createHttpApi } from './http'
import { createMockApi } from './mock'
import type { Api } from './types'

export type { Api } from './types'
export { ApiError, errorMessage } from './types'

function wantsMock(): boolean {
  const flag = new URLSearchParams(location.search).get('mock')
  if (flag === '0') return false
  return flag === '1' || import.meta.env.VITE_MOCK === '1'
}

export const api: Api = wantsMock() ? createMockApi() : createHttpApi()
