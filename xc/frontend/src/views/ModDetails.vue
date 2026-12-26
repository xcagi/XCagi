<template>
  <div class="mod-details">
    <div class="mod-header">
      <div class="mod-icon-large">
        <i :class="mod.icon || 'fa fa-puzzle-piece'"></i>
      </div>
      <div class="mod-info">
        <h2 class="mod-title">{{ mod.name }}</h2>
        <p class="mod-author">by {{ mod.author || 'Unknown' }}</p>
        <div class="mod-meta">
          <span class="version">v{{ mod.version }}</span>
          <span class="badge" v-if="mod.is_installed">已安装</span>
        </div>
      </div>
    </div>

    <div class="mod-content">
      <div class="mod-section">
        <h3><i class="fa fa-file-text-o"></i> 描述</h3>
        <p class="description">{{ mod.description || '暂无描述' }}</p>
      </div>

      <div class="mod-section" v-if="tools.length">
        <h3><i class="fa fa-wrench"></i> AI 可用工具 · 只读</h3>
        <div v-for="tool in tools" :key="tool.tool_id" class="dependencies-list">
          <div v-for="item in tool.actions" :key="item.action" class="dependency-item">
            <span class="dep-name">{{ item.description }}</span>
            <small style="overflow-wrap: anywhere">{{ tool.tool_id }}.{{ item.action }}</small>
          </div>
        </div>
      </div>

      <div class="mod-section" v-if="mod.dependencies && Object.keys(mod.dependencies).length > 0">
        <h3><i class="fa fa-plug"></i> 依赖关系</h3>
        <div class="dependencies-list">
          <div
            v-for="(version, depId) in mod.dependencies"
            :key="depId"
            class="dependency-item"
            :class="{ satisfied: isDependencySatisfied(depId) }"
          >
            <i :class="isDependencySatisfied(depId) ? 'fa fa-check-circle' : 'fa fa-exclamation-circle'"></i>
            <span class="dep-name">{{ depId }}</span>
            <span class="dep-version">{{ version }}</span>
          </div>
        </div>
      </div>

      <div class="mod-section" v-if="statistics">
        <h3><i class="fa fa-bar-chart"></i> 统计信息</h3>
        <div class="stats-grid">
          <div class="stat-item">
            <i class="fa fa-download"></i>
            <span class="stat-value">{{ statistics.total_downloads || 0 }}</span>
            <span class="stat-label">下载量</span>
          </div>
          <div class="stat-item">
            <i class="fa fa-star"></i>
            <span class="stat-value">{{ (statistics.avg_rating || 0).toFixed(1) }}</span>
            <span class="stat-label">平均评分</span>
          </div>
          <div class="stat-item">
            <i class="fa fa-users"></i>
            <span class="stat-value">{{ statistics.rating_count || 0 }}</span>
            <span class="stat-label">评分数</span>
          </div>
          <div class="stat-item">
            <i class="fa fa-refresh"></i>
            <span class="stat-value">{{ statistics.total_updates || 0 }}</span>
            <span class="stat-label">更新次数</span>
          </div>
        </div>
      </div>

      <div class="mod-section" v-if="ratings && ratings.length > 0">
        <h3><i class="fa fa-comments"></i> 用户评价 ({{ ratings.length }})</h3>
        <div class="ratings-list">
          <div v-for="rating in ratings" :key="rating.id" class="rating-item">
            <div class="rating-header">
              <div class="rating-stars">
                <i v-for="n in 5" :key="n" :class="['fa', n <= rating.rating ? 'fa-star' : 'fa-star-o']"></i>
              </div>
              <span class="rating-date">{{ formatDate(rating.created_at) }}</span>
            </div>
            <p class="rating-comment" v-if="rating.comment">{{ rating.comment }}</p>
            <p class="rating-user">
              <i class="fa fa-user"></i>
              {{ rating.user_id || '匿名用户' }}
            </p>
          </div>
        </div>
      </div>

      <div class="mod-section" v-if="!ratings || ratings.length === 0">
        <h3><i class="fa fa-comments"></i> 用户评价</h3>
        <p class="no-ratings">暂无评价，快来抢沙发吧！</p>
      </div>
    </div>

    <div class="mod-footer">
      <div class="rating-form" v-if="!mod.is_installed">
        <h4>评价此 MOD</h4>
        <div class="star-rating">
          <i v-for="n in 5" :key="n" :class="['fa', n <= userRating ? 'fa-star' : 'fa-star-o']" @click="userRating = n"></i>
        </div>
        <textarea v-model="userComment" placeholder="写下您的评价..." rows="3" class="comment-input"></textarea>
        <button class="btn btn-primary" @click="submitRating" :disabled="userRating === 0">提交评价</button>
      </div>

      <div class="action-buttons">
        <RouterLink v-if="entry" class="btn btn-lg btn-primary" :to="entry">进入模块</RouterLink>
        <button
          v-if="!mod.is_installed"
          class="btn btn-lg btn-primary"
          @click="$emit('install', mod)"
          :disabled="mod.installationInProgress"
        >
          <i class="fa fa-download"></i>
          {{ mod.installationInProgress ? '安装中...' : '安装 MOD' }}
        </button>

        <button v-else class="btn btn-lg btn-secondary" @click="$emit('uninstall', mod)" :disabled="mod.uninstallationInProgress">
          <i class="fa fa-trash"></i>
          {{ mod.uninstallationInProgress ? '卸载中...' : '卸载 MOD' }}
        </button>

        <button v-if="rollbackOption" type="button" class="btn btn-lg btn-secondary" :disabled="rollingBack" @click="rollbackVersion">
          {{ rollingBack ? '处理中…' : rollbackOption.cancel_pending ? `撤销待生效更新，保留 v${rollbackOption.to_version}` : `回滚到 v${rollbackOption.to_version}（重启后生效）` }}
        </button>

        <button v-if="hasUpdate" class="btn btn-lg btn-warning" @click="$emit('update', mod)" :disabled="mod.updateInProgress">
          <i class="fa fa-refresh"></i>
          {{ mod.updateInProgress ? '更新中...' : '更新 MOD' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch } from 'vue'
import { apiFetch } from '@/utils/apiBase'
import { useRouter } from 'vue-router'
import { resolveInstalledEntry } from '@/router/registerModRoutes'
import { appAlert } from '@/utils/appDialog'

export default {
  name: 'ModDetails',
  props: {
    mod: {
      type: Object,
      required: true,
    },
  },
  emits: ['install', 'uninstall', 'update', 'rolled-back'],
  setup(props, { emit }) {
    const router = useRouter()
    const tools = ref([])
    const entry = ref('')
    const userRating = ref(0)
    const userComment = ref('')
    const statistics = ref(null)
    const ratings = ref([])

    const rollbackOption = ref(null)
    const rollingBack = ref(false)
    const installedId = computed(() => props.mod.is_installed ? props.mod.pkg_id || props.mod.id : '')
    let revision = 0

    const loadRollback = async () => {
      const read = ++revision
      rollbackOption.value = null
      entry.value = ''
      tools.value = []
      if (!installedId.value) return
      if (props.mod.artifact === 'mod') {
        void apiFetch(`/api/mods/${encodeURIComponent(installedId.value)}?include_tools=true`)
          .then(response => response.ok ? response.json() : null)
          .then(body => {
            if (read === revision && body?.success) tools.value = body.data.ai_tools || []
          }).catch(() => { if (read === revision) tools.value = [] })
        if (router) void resolveInstalledEntry(router, installedId.value).then(path => {
          if (read === revision && path) entry.value = path
        })
      }
      try {
        const response = await apiFetch(`/api/mods/${encodeURIComponent(installedId.value)}/rollback`)
        if (!response.ok) return
        const { data } = await response.json()
        if (read === revision && data?.from_version && data?.to_version && typeof data.cancel_pending === 'boolean') {
          rollbackOption.value = data
        }
      } catch {
        // Only display actions backed by the current authenticated host response.
      }
    }
    watch([installedId, () => props.mod.version], loadRollback, { immediate: true })

    const rollbackVersion = async () => {
      const id = installedId.value
      const option = rollbackOption.value
      if (!id || !option || rollingBack.value) return
      rollingBack.value = true
      try {
        const query = new URLSearchParams({ from_version: option.from_version, to_version: option.to_version })
        const response = await apiFetch(`/api/mods/${encodeURIComponent(id)}/rollback?${query}`, { method: 'POST' })
        const result = await response.json()
        if (response.ok && result.success) {
          emit('rolled-back')
          await appAlert(result.message)
        } else {
          await appAlert(typeof result.detail === 'string' ? result.detail : '回滚未完成，请刷新后重试')
        }
      } catch {
        await appAlert('无法确认回滚结果，请刷新扩展状态')
      } finally {
        rollingBack.value = false
        if (installedId.value === id) await loadRollback()
      }
    }

    const isDependencySatisfied = (depId) => {
      if (depId === 'xcagi') return true
      return true
    }

    const hasUpdate = computed(() => {
      return props.mod.is_installed && props.mod.new_version && props.mod.new_version !== props.mod.version
    })

    const formatDate = (dateStr) => {
      if (!dateStr) return ''
      const date = new Date(dateStr)
      return date.toLocaleDateString('zh-CN')
    }

    const submitRating = async () => {
      if (userRating.value === 0) {
        await appAlert('请选择评分')
        return
      }

      try {
        const formData = new FormData()
        formData.append('rating', userRating.value)
        formData.append('comment', userComment.value)
        formData.append('user_id', 'current_user')

        const response = await apiFetch(`/api/mod-store/mod/${props.mod.id}/rate`, {
          method: 'POST',
          body: formData,
        })

        const data = await response.json()

        if (data.success) {
          await appAlert('评价成功！')
          userRating.value = 0
          userComment.value = ''
          loadDetails()
        } else {
          await appAlert(`评价失败：${data.error || data.detail}`)
        }
      } catch (error) {
        console.error('Rating submission failed:', error)
        await appAlert('评价失败，请重试')
      }
    }

    const loadDetails = async () => {
      try {
        const response = await apiFetch(`/api/mod-store/mod/${props.mod.id}/details`)
        const data = await response.json()

        if (data.success) {
          statistics.value = data.data.statistics
          ratings.value = data.data.ratings || []
        }
      } catch (error) {
        console.error('Failed to load mod details:', error)
      }
    }

    loadDetails()

    return {
      entry, userRating,
      userComment,
      statistics,
      ratings,
      tools,
      rollbackOption,
      rollingBack,
      rollbackVersion,
      isDependencySatisfied,
      hasUpdate,
      formatDate,
      submitRating,
    }
  },
}
</script>

<style scoped src="./ModDetails.css"></style>
