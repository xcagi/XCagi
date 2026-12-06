import type { RouteRecordRaw } from 'vue-router'

/** 基础入口路由：index.html 重定向 / 登录系列 / 对话 / 知识库 / 局域网授权 */
export const CORE_ROUTES: RouteRecordRaw[] = [
  {
    path: '/index.html',
    redirect: (to) => ({ path: '/', query: to.query, hash: to.hash }),
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('../../views/LoginView.vue'),
    meta: { title: '登录', publicAccess: true, hideChrome: true },
  },
  {
    path: '/login/help',
    name: 'login-help',
    component: () => import('../../views/LoginHelpView.vue'),
    meta: { title: '登录帮助', publicAccess: true, hideChrome: true },
  },
  {
    path: '/login/legal/:document(service-agreement|privacy-policy|model-recipients)',
    name: 'login-legal',
    component: () => import('../../views/LoginLegalView.vue'),
    props: true,
    meta: { title: '服务协议与隐私政策', publicAccess: true, hideChrome: true },
  },
  {
    path: '/login/register',
    name: 'login-register',
    component: () => import('../../views/RegisterView.vue'),
    meta: { title: '注册', publicAccess: true, hideChrome: true },
  },
  {
    path: '/login/forgot-account',
    name: 'login-forgot-account',
    component: () => import('../../views/ForgotAccountView.vue'),
    meta: { title: '忘记账号', publicAccess: true, hideChrome: true },
  },
  {
    path: '/login/forgot-password',
    name: 'login-forgot-password',
    component: () => import('../../views/ForgotPasswordView.vue'),
    meta: { title: '忘记密码', publicAccess: true, hideChrome: true },
  },
  {
    path: '/',
    name: 'chat',
    component: () => import('../../views/ChatView.vue'),
    props: (route) => ({
      workspaceTaskId: typeof route.query.taskId === 'string' ? route.query.taskId : '',
      workspaceConversationId: typeof route.query.taskId === 'string' && route.query.taskId.trim()
        ? String(route.query.conversation || route.query.taskId) : '',
    }),
    meta: { title: '智能对话' },
  },
  {
    path: '/workspaces/:taskId',
    name: 'task-workspace',
    // Legacy deep links only: all task conversations now render in the main chat.
    redirect: (route) => ({
      name: 'chat',
      query: { ...route.query, taskId: String(route.params.taskId || ''), conversation: String(route.query.conversation || route.params.taskId || '') },
      hash: route.hash,
    }),
  },
  {
    path: '/persy/knowledge',
    name: 'persy-knowledge',
    component: () => import('../../views/PersyKnowledgeView.vue'),
    props: (route) => ({ space: route.query.space === 'user-memory' ? 'user-memory' : undefined }),
    meta: { title: 'Persy 知识库' },
  },
  {
    path: '/saas-pricing',
    name: 'saas-pricing',
    component: () => import('../../views/SaasPricingView.vue'),
    meta: { title: '购买与费用' },
  },
  {
    path: '/lan-gate',
    name: 'lan-gate',
    component: () => import('../../views/LanGateView.vue'),
    meta: { title: '局域网授权', publicAccess: true, hideChrome: true },
  },
]
