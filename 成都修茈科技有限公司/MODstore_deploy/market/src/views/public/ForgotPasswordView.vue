<template>
  <div class="auth-page">
    <div class="auth-card">
      <h2>忘记密码</h2>
      <div v-if="msg" class="flash flash-ok" role="status">{{ msg }}</div>
      <div v-if="err" role="alert" class="flash flash-err">{{ err }}</div>

      <div v-if="step === 1" class="form-block">
        <div class="form-group">
          <label for="reset-email">注册邮箱</label>
          <input id="reset-email" v-model="email" type="email" class="input" required autocomplete="email" />
        </div>
        <button type="button" class="btn btn-primary-solid btn-block" :disabled="sending || countdown > 0" @click="sendCode">
          {{ countdown > 0 ? `${countdown}s 后可重发` : sending ? '发送中…' : '发送验证码' }}
        </button>
      </div>

      <div v-else class="form-block">
        <div class="form-group">
          <label for="reset-code">验证码</label>
          <input id="reset-code" v-model="code" class="input" maxlength="16" autocomplete="one-time-code" />
        </div>
        <div class="form-group">
          <label for="reset-new-password">新密码（至少 6 位）</label>
          <input id="reset-new-password" v-model="newPassword" type="password" class="input" minlength="6" autocomplete="new-password" />
        </div>
        <div class="form-group">
          <label for="reset-confirm-password">确认新密码</label>
          <input id="reset-confirm-password" v-model="confirmPassword" type="password" class="input" minlength="6" autocomplete="new-password" />
        </div>
        <button type="button" class="btn btn-primary-solid btn-block" :disabled="!canReset || resetting" @click="resetPw">
          {{ resetting ? '提交中…' : '重置密码' }}
        </button>
      </div>

      <p class="auth-footer">
        <router-link to="/login" class="link">返回登录</router-link>
      </p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/api'

const router = useRouter()
const step = ref(1)
const email = ref('')
const code = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const err = ref('')
const msg = ref('')
const sending = ref(false)
const resetting = ref(false)
const countdown = ref(0)
let timer: ReturnType<typeof setInterval> | null = null

const canReset = computed(
  () =>
    code.value.trim().length >= 4 &&
    newPassword.value.length >= 6 &&
    newPassword.value === confirmPassword.value,
)

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})

function startCooldown(sec: number) {
  countdown.value = sec
  if (timer) clearInterval(timer)
  timer = setInterval(() => {
    countdown.value -= 1
    if (countdown.value <= 0) {
      if (timer) clearInterval(timer)
      timer = null
    }
  }, 1000)
}

async function sendCode() {
  err.value = ''
  msg.value = ''
  const em = email.value.trim().toLowerCase()
  if (!em || !em.includes('@')) {
    err.value = '请填写有效邮箱'
    return
  }
  sending.value = true
  try {
    const res = await api.sendResetPasswordCode(em)
    msg.value = res.message || '若邮箱已注册，将收到验证码'
    step.value = 2
    startCooldown(60)
  } catch (e) {
    err.value = (e as Error)?.message || String(e)
  } finally {
    sending.value = false
  }
}

async function resetPw() {
  err.value = ''
  msg.value = ''
  if (!canReset.value) return
  resetting.value = true
  try {
    await api.resetPassword(email.value.trim().toLowerCase(), code.value.trim(), newPassword.value)
    msg.value = '密码已重置，请使用新密码登录'
    setTimeout(() => router.replace('/login'), 1200)
  } catch (e) {
    err.value = (e as Error)?.message || String(e)
  } finally {
    resetting.value = false
  }
}
</script>
