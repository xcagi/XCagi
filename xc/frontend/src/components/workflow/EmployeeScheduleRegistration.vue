<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import market from '@/api/xcmaxMarketProxy'

const props = defineProps<{ employeeId: string }>()
type Job = {
  result?: { task_id?: string }
  job_id: string
  employee_id: string
  task: string
  registration_enabled?: boolean
  registration_status?: string
  effective_start?: string | null
  effective_end?: string | null
  monthdays?: number[]
  monthly_rule?: string
  schedule_rule?: string
  weekdays?: number[]
  hour?: number
  minute?: number
  timezone?: string
  next_run_at?: string | null
  notify_on_result_ready?: boolean
}
type Form = { job: Job; start: string; end: string; notifyReady: boolean }
const forms = ref<Form[]>([])
const busy = ref(false)
const error = ref('')
const labels: Record<string, string> = {
  active: '已生效',
  upcoming: '待生效',
  expired: '已到期',
  disabled: '已停用',
  invalid: '有效期异常',
  confirmation_required: '计划待重新确认',
}
function historyTask(job: Job) {
  const task = job.result?.task_id
  return typeof task === 'string' ? task.trim() : ''
}
function utcInput(value?: string | null) {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.valueOf()) ? '' : date.toISOString().slice(0, 19)
}

async function refresh() {
  const result = (await market.localEmployeeCronJobs()) as { jobs: Job[] }
  forms.value = result.jobs
    .filter((job) => job.employee_id === props.employeeId)
    .map((job) => ({
      job,
      start: utcInput(job.effective_start),
      end: utcInput(job.effective_end),
      notifyReady: job.notify_on_result_ready === true,
    }))
}

async function save(form: Form, enabled: boolean) {
  busy.value = true
  error.value = ''
  try {
    const window = enabled
      ? {
          notify_on_result_ready: form.notifyReady,
          ...(form.job.monthly_rule ? { monthly_rule: form.job.monthly_rule } : {}),
          ...(form.job.schedule_rule ? { schedule_rule: form.job.schedule_rule } : {}),
          effective_start:
            form.start === utcInput(form.job.effective_start)
              ? form.job.effective_start
              : form.start
                ? new Date(form.start + 'Z').toISOString()
                : null,
          effective_end:
            form.end === utcInput(form.job.effective_end)
              ? form.job.effective_end
              : form.end
                ? new Date(form.end + 'Z').toISOString()
                : null,
        }
      : undefined
    await market.localSetEmployeeCronRegistration(form.job.job_id, enabled, window)
    await refresh()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '定时登记更新失败'
  } finally {
    busy.value = false
  }
}

onMounted(() =>
  refresh().catch(() => {
    error.value = '定时登记读取失败'
  }),
)
</script>

<template>
  <section v-if="forms.length || error" aria-label="定时登记">
    <h3>定时登记</h3>
    <p v-if="error" role="alert">{{ error }}</p>
    <form v-for="form in forms" :key="form.job.job_id" @submit.prevent="save(form, true)">
      <fieldset :disabled="busy">
        <legend>{{ form.job.task || form.job.job_id }} · {{ labels[form.job.registration_status || ''] || '未登记' }}</legend>
        <template v-if="form.job.monthdays?.length">
          <p>
            每月 {{ form.job.monthdays.join('、') }} 日 {{ String(form.job.hour).padStart(2, '0') }}:{{
              String(form.job.minute).padStart(2, '0')
            }}（{{ form.job.timezone }}）
          </p>
          <small>当月没有该日期时跳过。</small>
        </template>
        <p v-else>
          星期 {{ (form.job.weekdays || [1, 2, 3, 4, 5, 6, 7]).join('、') }} · {{ String(form.job.hour ?? 0).padStart(2, '0') }}:{{
            String(form.job.minute ?? 0).padStart(2, '0')
          }}（{{ form.job.timezone || '宿主时区' }}）
        </p>
        <small>变更日期、时刻或时区后，请重新确认登记。重复时刻取首次，空缺时刻按原规则顺延。</small>
        <small v-if="form.job.registration_status === 'confirmation_required'"
          >旧登记未确认当前计划，暂停新轮次；原任务和历史回执保留。</small
        >
        <small v-if="form.job.next_run_at">下一计划时间 {{ form.job.next_run_at }}</small>
        <RouterLink
          v-if="historyTask(form.job)"
          :to="{ name: 'employee-workbench', query: { employee: form.job.employee_id, task: historyTask(form.job) } }"
        >
          历次运行
        </RouterLink>
        <label>开始时间（UTC）<input type="datetime-local" step="1" v-model="form.start" /></label>
        <label>结束时间（UTC）<input type="datetime-local" step="1" v-model="form.end" /></label>
        <small>留空表示该方向不限时间，结束时停止准入新轮次。</small>
        <label class="result-notice"><input type="checkbox" v-model="form.notifyReady" />结果核验通过后提醒我</label>
        <small>仅提醒登记后新轮次的已核验结果。提醒不代表已读或签收，可随时取消。</small>
        <button type="submit">
          {{ form.job.registration_enabled ? '保存登记' : form.job.monthdays?.length ? '确认月度计划并启用' : '启用登记' }}
        </button>
        <button v-if="form.job.registration_enabled" type="button" @click="save(form, false)">停用登记</button>
      </fieldset>
    </form>
  </section>
</template>

<style scoped>
fieldset {
  display: grid;
  gap: 0.5rem;
  margin-block: 0.5rem;
}
label {
  display: grid;
  gap: 0.2rem;
}
.result-notice {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}
</style>
