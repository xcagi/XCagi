<script setup lang="ts">
import { MODEL_PAYMENT_SECTIONS } from '@/constants/modelServiceNavigation'
import type { ModelPaymentCtx } from './assemble'

const props = defineProps<{ tm: ModelPaymentCtx }>()

const { isOffline, membershipPlans, loadingMembershipPlans, loadMembershipPlans, openMarketPlan } = props.tm
</script>

<template>
  <details class="mp-fold">
    <summary class="mp-fold-title">{{ MODEL_PAYMENT_SECTIONS.membership.label }}</summary>
    <p v-if="isOffline" role="status">联网后可查看市场会员套餐。</p>
    <p v-else-if="loadingMembershipPlans" role="status">正在读取市场会员套餐…</p>
    <div v-else-if="!membershipPlans.length">
      <p role="status">暂未取得可用的市场会员套餐。</p>
      <button class="mp-hero-btn" type="button" @click="loadMembershipPlans()">重新加载套餐</button>
    </div>
    <template v-else>
      <article v-for="plan in membershipPlans" :key="plan.id" class="mp-plan-row">
        <div>
          <h3>{{ plan.title }}</h3>
          <p>{{ plan.description }}</p>
          <ul>
            <li v-for="feature in plan.features" :key="feature">{{ feature }}</li>
          </ul>
        </div>
        <div class="mp-plan-action">
          <strong>¥{{ plan.price }}</strong>
          <button class="mp-hero-btn" type="button" :aria-label="`在市场查看 ${plan.title}`" @click="openMarketPlan(plan)">去市场</button>
        </div>
      </article>
    </template>
  </details>
</template>

<style scoped src="./model-payment.css"></style>
