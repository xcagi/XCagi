<template>
  <div class="auth-page">
    <div class="auth-card">
      <h2>邮箱验证码登录</h2>

      <div v-if="err" role="alert" class="flash flash-err">{{ err }}</div>
      <div v-if="sent" class="flash flash-ok" role="status">验证码已发送，请查收邮箱</div>

      <form v-if="!codeSent" @submit.prevent="sendCode">
        <div class="form-group">
          <label for="login-email">邮箱地址</label>
          <input id="login-email" v-model="email" type="email" autocomplete="email" class="input" required placeholder="your@email.com" />
        </div>
        <button type="submit" class="btn btn-primary-solid btn-block" :disabled="loading">
          {{ loading ? '发送中...' : '发送验证码' }}
        </button>
      </form>

      <form v-else @submit.prevent="doLogin">
        <div class="form-group">
          <label for="login-email">邮箱地址</label>
          <input id="login-email" v-model="email" type="email" class="input" disabled />
        </div>
        <div class="form-group">
          <label for="login-code">验证码</label>
          <input id="login-code" v-model="code" type="text" autocomplete="one-time-code" class="input" required placeholder="6位验证码" maxlength="6" />
        </div>
        <div class="countdown" v-if="countdown > 0">{{ countdown }}s 后可重新发送</div>
        <button v-else class="btn btn-text" @click.prevent="resendCode">重新发送验证码</button>
        <button type="submit" class="btn btn-primary-solid btn-block" :disabled="loading">
          {{ loading ? '登录中...' : '登录' }}
        </button>
      </form>

      <p class="auth-footer">
        <router-link :to="{ name: 'login', query: route.query }" class="link">← 返回密码登录</router-link>
      </p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { api } from '@/api'
import { useAuthStore } from '@/stores/auth'
import { pickRedirectFromRoute } from '@/authPaths'

const router = useRouter()
const route = useRoute()
const email = ref('')
const code = ref('')
const err = ref('')
const loading = ref(false)
const sent = ref(false)
const codeSent = ref(false)
const countdown = ref(0)
const authStore = useAuthStore()

let timer: ReturnType<typeof setInterval> | null = null

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error || '请求失败')
}

onMounted(() => {
  const storedEmail = sessionStorage.getItem('login_email')
  if (storedEmail) email.value = storedEmail
})

function startCountdown() {
  countdown.value = 60
  if (timer) clearInterval(timer)
  timer = setInterval(() => {
    countdown.value--
    if (countdown.value <= 0 && timer !== null) clearInterval(timer)
  }, 1000)
}

async function sendCode() {
  err.value = ''
  loading.value = true
  try {
    await api.sendVerificationCode(email.value)
    codeSent.value = true
    sent.value = true
    sessionStorage.setItem('login_email', email.value)
    startCountdown()
  } catch (e: unknown) {
    err.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

async function resendCode() {
  sent.value = false
  await sendCode()
}

async function doLogin() {
  err.value = ''
  loading.value = true
  try {
    await authStore.loginWithCode(email.value, code.value)
    const dest = pickRedirectFromRoute(route)
    await router.replace(dest)
  } catch (e: unknown) {
    err.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.btn-text {
  background: none;
  border: none;
  color: var(--wb-text-muted, #86868b);
  cursor: pointer;
  font-size: 13px;
  padding: 4px 0;
  margin-bottom: 8px;
}

.btn-text:hover {
  color: var(--wb-text-primary, #1d1d1f);
}

.countdown {
  font-size: 12px;
  color: var(--wb-text-muted, #86868b);
  text-align: center;
  margin-bottom: 8px;
}
</style>
