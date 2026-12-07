<template>
  <div class="company-step">
    <div class="company-introduction">
      <p class="eyebrow">认识您的企业</p>
      <h1>您的企业名称是</h1>
      <label class="field-label" for="onboarding-company">公司或团队名称</label>
      <input id="onboarding-company" :value="modelValue" class="company-input" maxlength="256" placeholder="输入企业名称，按 Enter 确认" autocomplete="organization" @input="$emit('update:modelValue', ($event.target as HTMLInputElement).value)" @keydown.enter="onEnter" />
      <p class="field-hint">使用熟悉的简称也可以。完成登录后，我们会保存您的选择。</p>
      <button type="button" class="btn primary" :disabled="!modelValue.trim()" @click="proceed">让 XC 认识我的公司 <span aria-hidden="true">→</span></button>
    </div>
  </div>
</template>
<script setup lang="ts">
const props = defineProps<{ modelValue: string }>()
const emit = defineEmits<{ 'update:modelValue': [value: string]; continue: [] }>()
function proceed() { if (props.modelValue.trim()) emit('continue') }
function onEnter(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  proceed()
}
</script>
