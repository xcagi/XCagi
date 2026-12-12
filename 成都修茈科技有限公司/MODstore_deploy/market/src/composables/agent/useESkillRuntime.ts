import { ref, onMounted, onScopeDispose, watch } from 'vue'
import { skillRegistry } from '../../utils/agent/agentSkillRegistry'
import type { ESkillDef, AgentSkill } from '../../types/agent'
import { api } from '../../api'

import { useAuthStore } from '../../stores/auth'
import { waitForReceipt } from '../../application/workbenchReceipt'
import { skillList, skillResult, skillRevision } from '../../application/butlerSkills'

function adaptRemoteSkill(def: ESkillDef, owner: AbortSignal): AgentSkill {
  return {
    id: `remote:${def.skill_id}`,
    name: def.name,
    description: def.description,
    version: def.version,
    trigger: {
      keywords: def.trigger_keywords || [],
      intent: def.trigger_intent || [],
    },
    permission: def.permission,
    metadata: {
      author: 'remote',
      created_at: new Date(def.created_at).getTime(),
      evolution_count: 0,
      usage_count: def.usage_count,
    },
    async execute(context, args) {
      try {
        const res = await waitForReceipt(
          210_000,
          (signal) =>
            api.runESkill(
              def.id,
              {
                input_data: {
                  ...args,
                  context: {
                    route: context.route,
                    userMessage: context.userMessage,
                    pageSummary: context.pageSummary,
                  },
                  args: args || {},
                },
              },
              signal,
            ),
          context.signal ? AbortSignal.any([owner, context.signal]) : owner,
        )
        return skillResult(res, def.id)
      } catch (e: unknown) {
        return { success: false, message: e instanceof Error ? e.message : String(e) }
      }
    },
  }
}

export function useESkillRuntime() {
  const remoteSkills = ref<ESkillDef[]>([])
  const loading = ref(false)
  const error = ref('')

  const auth = useAuthStore()
  const registered = new Set<AgentSkill>()
  let current: AbortController | undefined

  function clear() {
    current?.abort()
    current = undefined
    for (const skill of registered) {
      if (skillRegistry.getById(skill.id) === skill) skillRegistry.unregister(skill.id)
    }
    registered.clear()
    remoteSkills.value = []
    loading.value = false
    error.value = ''
  }

  async function fetchAndRegisterRemoteSkills() {
    clear()
    const request = new AbortController()
    current = request
    loading.value = true
    try {
      const data = await waitForReceipt(12_000, (signal) => api.listButlerSkills(signal), request.signal)
      if (current !== request) return
      const rows = skillList(data).filter((def) => def.can_execute !== false)
      remoteSkills.value = rows
      for (const def of rows) {
        if (def.is_active && def.permission === 'execute') {
          const skill = adaptRemoteSkill(def, request.signal)
          skillRegistry.register(skill)
          registered.add(skill)
        }
      }
    } catch (e: unknown) {
      if (current === request) error.value = e instanceof Error ? e.message : String(e)
    } finally {
      if (current === request) loading.value = false
    }
  }

  function reload() {
    if (auth.user?.id) void fetchAndRegisterRemoteSkills()
    else clear()
  }
  watch([() => auth.user?.id, skillRevision], reload, { flush: 'sync' })
  onMounted(reload)
  onScopeDispose(clear)

  return { remoteSkills, loading, error, fetchAndRegisterRemoteSkills }
}
