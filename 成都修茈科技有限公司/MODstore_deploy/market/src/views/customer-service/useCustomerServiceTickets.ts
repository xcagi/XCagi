/**
 * 侧栏工单列表状态与动作（原单文件机械迁出）。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useAuthStore } from '../../stores/auth'
import { ApiError } from '../../infrastructure/http/client'
import { ACCESS_TOKEN_KEY, getAccessToken } from '../../infrastructure/storage/tokenStore'
import { api } from '../../api'
import { ticketLifecycleLabel } from '../../utils/csTicketLifecycle'
import { asUnknownRecord } from '../../utils/typeNarrowing'
import type { CustomerTicket } from './customerServiceTypes'

export type TicketListState = 'loading' | 'ready' | 'error' | 'unauthorized' | 'forbidden'

export function useCustomerServiceTickets(clearConversation: () => void, options: { recheckOnTokenRotation?: boolean } = {}) {
  const auth = useAuthStore()
  const listState = ref<TicketListState>('loading')
  let accountToken = getAccessToken()
  const tickets = ref<CustomerTicket[]>([])
  const expandedTicketIds = ref<Set<number>>(new Set())
  let listGeneration = 0

  const allTicketsExpanded = computed(() => tickets.value.length > 0 && expandedTicketIds.value.size >= tickets.value.length)

  function isTicketExpanded(id: unknown) {
    return expandedTicketIds.value.has(Number(id))
  }

  function toggleTicket(id: unknown) {
    const n = Number(id)
    if (!n) return
    const next = new Set(expandedTicketIds.value)
    if (next.has(n)) next.delete(n)
    else next.add(n)
    expandedTicketIds.value = next
  }

  function toggleAllTickets() {
    if (allTicketsExpanded.value) {
      expandedTicketIds.value = new Set()
      return
    }
    expandedTicketIds.value = new Set(tickets.value.map((t) => Number(t.id)).filter((n) => n > 0))
  }

  function preferExpandWaitingTickets(items: CustomerTicket[]) {
    const waiting = items
      .filter((t) => ticketLifecycleLabel(t) === '待补充')
      .map((t) => Number(t.id))
      .filter((n) => n > 0)
    // 默认全收起；仅自动展开一条「待补充」，避免刷屏
    expandedTicketIds.value = new Set(waiting.slice(0, 1))
  }

  function clearTickets() {
    tickets.value = []
    expandedTicketIds.value = new Set()
    clearConversation()
  }

  function resetIdentity() {
    ++listGeneration
    accountToken = getAccessToken()
    clearTickets()
    // The independent website does not initialize the market profile store.
    // A rotated token must be rechecked by the original authenticated API,
    // never by reusing a prior ticket list or treating token presence as authorization.
    if (accountToken && (auth.user || options.recheckOnTokenRotation)) void loadTickets()
    else listState.value = 'unauthorized'
  }

  function onStorage(event: StorageEvent) {
    if ((event.key === ACCESS_TOKEN_KEY || event.key === null) && accountToken !== getAccessToken()) resetIdentity()
  }

  watch(() => auth.user?.id, resetIdentity, { flush: 'sync' })
  onMounted(() => window.addEventListener('storage', onStorage))
  onBeforeUnmount(() => {
    ++listGeneration
    window.removeEventListener('storage', onStorage)
  })

  async function loadTickets() {
    const generation = ++listGeneration
    const token = getAccessToken()
    if (token !== accountToken) {
      accountToken = token
      clearTickets()
    }
    if (!token) {
      clearTickets()
      listState.value = 'unauthorized'
      return
    }
    listState.value = 'loading'
    try {
      const res = asUnknownRecord(await api.customerServiceTickets())
      if (generation !== listGeneration) return
      if (token !== getAccessToken()) return resetIdentity()
      if (res.ok === false || !Array.isArray(res.items) || !res.items.every(item =>
        item && (typeof item.id === 'number' || typeof item.id === 'string') && Number.isSafeInteger(Number(item.id)) && Number(item.id) > 0
      )) throw new Error('Invalid ticket list')
      tickets.value = res.items as CustomerTicket[]
      preferExpandWaitingTickets(tickets.value)
      listState.value = 'ready'
    } catch (error) {
      if (generation !== listGeneration) return
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        clearTickets()
        listState.value = error.status === 401 ? 'unauthorized' : 'forbidden'
      } else if (token !== getAccessToken()) {
        resetIdentity()
      } else {
        listState.value = 'error'
      }
    }
  }

  return {
    tickets, listState, expandedTicketIds, allTicketsExpanded,
    isTicketExpanded, toggleTicket, toggleAllTickets, preferExpandWaitingTickets, loadTickets,
  }
}

export type CustomerServiceTickets = ReturnType<typeof useCustomerServiceTickets>
