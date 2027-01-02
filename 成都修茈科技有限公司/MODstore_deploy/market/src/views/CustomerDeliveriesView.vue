<template>
  <main class="customer-deliveries">
    <header class="delivery-hero">
      <div>
        <p>ACCOUNT DELIVERY</p>
        <h1>我的交付</h1>
        <span>软件买断与业务定制分别收费。定制按确认的需求和报价付款后生产；已购历史套餐继续按原约定交付。</span>
      </div>
      <button type="button" :disabled="loading" @click="load">
        {{ loading ? '刷新中…' : '刷新进度' }}
      </button>
    </header>

    <section class="delivery-rules" aria-label="交付规则">
      <article>
        <strong>1</strong>
        <div><b>开通软件永久授权</b><span>标准软件永久使用，业务定制独立报价</span></div>
      </article>
      <article>
        <strong>2</strong>
        <div><b>确认定制范围和费用</b><span>历史套餐内含的首次交付仍按原权益履行</span></div>
      </article>
      <article>
        <strong>3</strong>
        <div><b>客户本人验收安装</b><span>下载令牌与安装回执同步到交付中心</span></div>
      </article>
    </section>

    <div v-if="message" class="notice is-ok">{{ message }}</div>
    <div v-if="error" class="notice is-error">{{ error }}</div>

    <SolutionIntakeFollowup />
    <EnterpriseSolutionOffers @consultation="selectConsultation" />

    <section class="create-card">
      <header>
        <div>
          <h2>提交定制交付</h2>
          <p>按已购权益判断是否包含首次交付；独立定制确认报价并付款后开始。</p>
        </div>
        <button type="button" class="toggle-button" :disabled="creating" @click="formOpen = !formOpen; confirmed = false">{{ formOpen ? '收起' : '新建需求' }}</button>
      </header>
      <form v-if="formOpen" @submit.prevent="createDelivery">
        <label
          ><span>交付类型</span
          ><select v-model="form.kind">
            <option value="module">定制业务模块</option>
            <option value="employee">定制 AI 员工</option>
            <option value="bundle">Mod + AI 员工</option>
          </select></label
        >
        <label
          ><span>需求名称</span
          ><input v-model.trim="form.title" required minlength="2" maxlength="128" placeholder="例如：合同审核与风险复核"
        /></label>
        <label class="is-wide"
          ><span>需求说明</span
          ><textarea v-model.trim="form.requirements" required minlength="8" rows="4" placeholder="写清业务输入、处理步骤和希望的输出。" />
        </label>
        <label class="is-wide"
          ><span>验收标准</span
          ><textarea v-model.trim="form.acceptance_criteria" required minlength="4" rows="3" placeholder="写清可以判定通过或返工的标准。" />
        </label>
        <label><span>建议标识（可选）</span><input v-model.trim="form.suggested_id" maxlength="64" placeholder="contract-review" /></label>
        <label v-if="source" class="is-wide">
          <input v-model="confirmed" type="checkbox" style="width: auto" required :disabled="creating" />
          确认将上述需求关联到原咨询 {{ source.order }}。本次费用另行核价，不沿用原报价。
        </label>
        <button v-if="source" type="button" :disabled="creating" @click="selectConsultation(null)">取消关联并清空</button>
        <button type="submit" class="primary" :disabled="creating || (!!source && !confirmed)">{{ creating ? '提交中…' : '提交定制需求' }}</button>
      </form>
    </section>

    <section class="delivery-list" aria-label="我的定制交付工单">
      <div v-if="loading && !tickets.length" class="empty">正在读取交付证据…</div>
      <div v-else-if="!tickets.length" class="empty">暂无定制交付工单。</div>
      <article v-for="ticket in tickets" v-else :key="ticket.id" class="ticket-card">
        <header>
          <div>
            <div class="ticket-title">
              <h2>{{ ticket.custom_delivery?.title || ticket.title }}</h2>
              <span>{{ ticket.custom_delivery?.pricing_label }}</span>
            </div>
            <p>{{ ticket.ticket_no }} · {{ kindLabel(ticket.custom_delivery?.kind) }}</p>
          </div>
          <strong :class="`stage is-${ticket.custom_delivery?.stage || 'queued'}`">{{
            ticket.custom_delivery?.stage_label || ticket.custom_delivery?.stage
          }}</strong>
        </header>

        <div v-if="ticket.custom_delivery?.pricing_mode === 'post_delivery_addon'" class="commerce-strip">
          <b>独立定制开发</b>
          <span v-if="ticket.custom_delivery?.crm?.quote?.amount"
            >报价 {{ money(ticket.custom_delivery.crm.quote.amount, ticket.custom_delivery.crm.quote.currency) }} ·
            {{ ticket.custom_delivery.crm.quote.quote_no || '待发送报价单' }}</span
          >
          <span v-else>{{ (ticket.custom_delivery?.commerce_blockers || []).join('、') || '待报价付款' }}</span>
          <PrivateDeliveryQuoteCard
            v-if="ticket.custom_delivery?.crm?.quote?.revision"
            :quote="ticket.custom_delivery.crm.quote"
            :busy="busyQuote === ticket.id"
            @decide="(decision) => decideQuote(ticket, decision)"
          />
          <small>真实支付订单确认后，生产员工才会自动开始。</small>
          <div v-if="canPay(ticket)" class="payment-actions">
            <a v-if="paymentStatusPath(ticket)" :href="paymentStatusPath(ticket)">查看当前支付单</a>
            <button v-if="!ticket.custom_delivery?.crm?.quote?.revision || !paymentStatusPath(ticket)" type="button" class="primary" :disabled="busyPayment === ticket.id" @click="startPayment(ticket)">
              {{ busyPayment === ticket.id ? '正在创建支付单…' : ticket.custom_delivery?.crm?.payment?.reference ? '重新发起支付' : '支付已确认报价' }}
            </button>
          </div>
        </div>

        <dl>
          <div>
            <dt>需求</dt>
            <dd>{{ ticket.custom_delivery?.requirements }}</dd>
          </div>
          <div>
            <dt>验收标准</dt>
            <dd>{{ ticket.custom_delivery?.acceptance_criteria }}</dd>
          </div>
          <div>
            <dt>质量门</dt>
            <dd>{{ ticket.custom_delivery?.gate_message || '等待生产运行结果' }}</dd>
          </div>
        </dl>

        <section v-if="canDecide(ticket)" class="decision-box">
          <strong>请由购买账户本人验收</strong>
          <textarea v-model.trim="decisionNotes[ticket.id]" rows="2" placeholder="验收意见；如要返工，请至少写 4 个字。" />
          <div>
            <button type="button" class="ghost" :disabled="busyId === ticket.id" @click="decide(ticket, 'rework')">要求返工</button
            ><button type="button" class="primary" :disabled="busyId === ticket.id" @click="decide(ticket, 'accept')">本人确认验收</button>
          </div>
        </section>

        <section v-if="canInstall(ticket)" class="artifact-box">
          <header>
            <div><strong>下载并安装定制产物</strong><span>回执令牌仅在本次下载后签发，且只能使用一次。</span></div>
          </header>
          <div v-for="artifact in ticket.custom_delivery?.artifacts || []" :key="`${artifact.kind}:${artifact.id}`" class="artifact-row">
            <div>
              <b>{{ artifact.id }}</b
              ><span>{{ artifact.kind === 'employee' ? 'AI 员工包' : 'Mod 模块' }}</span>
            </div>
            <button
              type="button"
              class="ghost"
              :disabled="busyArtifact === artifactKey(ticket, artifact)"
              @click="downloadArtifact(ticket, artifact)"
            >
              下载产物
            </button>
            <input v-model.trim="installVersions[artifactKey(ticket, artifact)]" placeholder="已安装版本，例 1.0.0" />
            <button
              type="button"
              class="primary"
              :disabled="!downloadTokens[artifactKey(ticket, artifact)] || busyArtifact === artifactKey(ticket, artifact)"
              @click="confirmInstalled(ticket, artifact)"
            >
              确认桌面端已安装
            </button>
          </div>
        </section>

        <footer v-if="ticket.custom_delivery?.stage === 'delivered'">✓ 客户验收和全部安装回执已闭环</footer>
      </article>
    </section>
  </main>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { api } from '../api'
import EnterpriseSolutionOffers from '../components/EnterpriseSolutionOffers.vue'
import SolutionIntakeFollowup from '../components/SolutionIntakeFollowup.vue'
import PrivateDeliveryQuoteCard from '@host/components/privateMod/PrivateDeliveryQuoteCard.vue'
import type { DeliveryConsultation, CustomerDeliveryCreateInput, CustomerDeliveryArtifact, CustomerDeliveryTicket } from '../api/delivery'

const tickets = ref<CustomerDeliveryTicket[]>([])
const loading = ref(false)
const creating = ref(false)
const formOpen = ref(false)
const busyId = ref<number | null>(null)
const busyArtifact = ref('')
const busyPayment = ref<number | null>(null)
const busyQuote = ref<number | null>(null)
const message = ref('')
const error = ref('')
const decisionNotes = reactive<Record<number, string>>({})
const downloadTokens = reactive<Record<string, string>>({})
const installVersions = reactive<Record<string, string>>({})
const blank = { kind: 'bundle' as const, title: '', requirements: '', acceptance_criteria: '', suggested_id: '' }
const form = reactive<Omit<CustomerDeliveryCreateInput, 'landing_contact_id' | 'approval_digest'>>({ ...blank })
const source = shallowRef<DeliveryConsultation | null>(null)
const confirmed = ref(false)
watch(form, () => { confirmed.value = false }, { flush: 'sync' })

function selectConsultation(next: DeliveryConsultation | null) {
  if (!next && !source.value) return
  if (next && creating.value) return
  const hasDraft = form.title || form.requirements || form.acceptance_criteria || form.suggested_id
  if (next && hasDraft && !window.confirm('用所选原咨询替换当前草稿？')) return
  confirmed.value = false
  source.value = next
  Object.assign(form, blank)
  if (next) {
    const { title, requirements, acceptance_criteria } = next
    Object.assign(form, { title, requirements, acceptance_criteria })
    formOpen.value = true
  }
}

function describeError(value: unknown): string {
  return value instanceof Error ? value.message : String(value)
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const result = await api.customerDeliveryList(50)
    tickets.value = result.items || []
    for (const ticket of tickets.value) {
      for (const artifact of ticket.custom_delivery?.artifacts || []) {
        const key = artifactKey(ticket, artifact)
        downloadTokens[key] = localStorage.getItem(`xcagi-delivery-token:${key}`) || ''
      }
    }
  } catch (value) {
    error.value = describeError(value)
  } finally {
    loading.value = false
  }
}

async function createDelivery() {
  if (creating.value || (source.value && !confirmed.value)) return
  creating.value = true
  error.value = ''
  message.value = ''
  try {
    const selected = source.value
    const body: CustomerDeliveryCreateInput = { ...form }
    if (selected) {
      const binding = await selected.verify()
      if (selected !== source.value || !confirmed.value) return
      if (!binding) {
        selectConsultation(null)
        throw new Error('原咨询或报价已变更，请重新选择并确认。')
      }
      Object.assign(body, binding)
    }
    const created = await api.customerDeliveryCreate(body)
    message.value = created.custom_delivery?.pricing_label || '定制交付已提交'
    selectConsultation(null)
    Object.assign(form, blank)
    formOpen.value = false
    await load()
  } catch (value) {
    error.value = describeError(value)
  } finally {
    confirmed.value = false
    creating.value = false
  }
}

function canDecide(ticket: CustomerDeliveryTicket): boolean {
  const acceptance = String(ticket.custom_delivery?.acceptance_status || 'pending')
  return ticket.custom_delivery?.stage === 'acceptance' && ticket.custom_delivery?.gate_ok === true && acceptance !== 'accepted'
}

function canInstall(ticket: CustomerDeliveryTicket): boolean {
  return (
    ticket.custom_delivery?.acceptance_status === 'accepted' &&
    ticket.custom_delivery?.commerce_ready === true &&
    Boolean(ticket.custom_delivery?.artifacts?.length) &&
    ticket.custom_delivery?.stage !== 'delivered'
  )
}

function canPay(ticket: CustomerDeliveryTicket): boolean {
  return (
    ticket.custom_delivery?.pricing_mode === 'post_delivery_addon' &&
    ticket.custom_delivery?.crm?.quote?.status === 'accepted' &&
    ticket.custom_delivery?.crm?.payment?.status !== 'paid'
  )
}

function paymentStatusPath(ticket: CustomerDeliveryTicket): string {
  const payment = ticket.custom_delivery?.crm?.payment
  if (!payment?.reference) return ''
  return payment.checkout_path || `/market/checkout/${encodeURIComponent(payment.reference)}`
}

async function decideQuote(ticket: CustomerDeliveryTicket, decision: {
  revision: number; terms_sha256: string; action: 'accept' | 'counter' | 'reject'; counter_amount?: string
}) {
  if (busyQuote.value !== null) return
  busyQuote.value = ticket.id
  error.value = ''
  message.value = ''
  try {
    await api.customerDeliveryQuoteDecision(ticket.id, decision)
    await load()
  } catch (value) {
    const failure = describeError(value)
    await load()
    error.value = failure
  } finally {
    busyQuote.value = null
  }
}

async function startPayment(ticket: CustomerDeliveryTicket) {
  busyPayment.value = ticket.id
  error.value = ''
  message.value = ''
  try {
    const checkout = await api.customerDeliveryCheckout(ticket.id, 'alipay')
    if (checkout.redirect_url) {
      window.location.assign(checkout.redirect_url)
      return
    }
    const target = checkout.checkout_path || `/market/checkout/${encodeURIComponent(checkout.order_id)}`
    window.location.assign(target)
  } catch (value) {
    error.value = describeError(value)
  } finally {
    busyPayment.value = null
  }
}

async function decide(ticket: CustomerDeliveryTicket, action: 'accept' | 'rework') {
  const note = decisionNotes[ticket.id] || (action === 'accept' ? '客户本人确认产物符合验收标准' : '')
  if (action === 'rework' && note.trim().length < 4) {
    error.value = '请填写至少 4 个字的返工意见'
    return
  }
  busyId.value = ticket.id
  error.value = ''
  try {
    await api.customerDeliveryDecision(ticket.id, action, note)
    message.value = action === 'accept' ? '客户验收已记录，请下载并安装产物' : '返工意见已送达生产员工'
    await load()
  } catch (value) {
    error.value = describeError(value)
  } finally {
    busyId.value = null
  }
}

function artifactKey(ticket: CustomerDeliveryTicket, artifact: CustomerDeliveryArtifact): string {
  return `${ticket.id}:${artifact.kind}:${artifact.id}`
}

async function downloadArtifact(ticket: CustomerDeliveryTicket, artifact: CustomerDeliveryArtifact) {
  const key = artifactKey(ticket, artifact)
  busyArtifact.value = key
  error.value = ''
  try {
    const result = await api.customerDeliveryDownload(ticket.id, artifact)
    const url = URL.createObjectURL(result.blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = result.filename
    anchor.click()
    URL.revokeObjectURL(url)
    downloadTokens[key] = result.receiptToken
    localStorage.setItem(`xcagi-delivery-token:${key}`, result.receiptToken)
    message.value = '产物已下载。请在 XCAGI 桌面端完成导入后再提交安装回执。'
  } catch (value) {
    error.value = describeError(value)
  } finally {
    busyArtifact.value = ''
  }
}

async function confirmInstalled(ticket: CustomerDeliveryTicket, artifact: CustomerDeliveryArtifact) {
  const key = artifactKey(ticket, artifact)
  const token = downloadTokens[key]
  if (!token) return
  busyArtifact.value = key
  error.value = ''
  try {
    await api.customerDeliveryInstalled(ticket.id, {
      artifact_kind: artifact.kind,
      artifact_id: artifact.id,
      installed_version: installVersions[key] || '',
      host: `XCAGI Desktop ${navigator.platform || ''}`.trim(),
      receipt_token: token,
    })
    localStorage.removeItem(`xcagi-delivery-token:${key}`)
    downloadTokens[key] = ''
    message.value = '安装回执已同步到客户交付中心'
    await load()
  } catch (value) {
    error.value = describeError(value)
  } finally {
    busyArtifact.value = ''
  }
}

function kindLabel(value?: string): string {
  return (
    ({ module: '定制业务模块', employee: '定制 AI 员工', bundle: 'Mod + AI 员工' } as Record<string, string>)[value || ''] || '定制交付'
  )
}

function money(amount?: number, currency?: string): string {
  return `${currency || 'CNY'} ${Number(amount || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}`
}

onMounted(() => void load())
</script>

<style scoped src="./CustomerDeliveriesView.css"></style>
