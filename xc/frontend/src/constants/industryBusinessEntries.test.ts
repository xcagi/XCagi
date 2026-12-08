import { describe, expect, it } from 'vitest'
import { modRouteGlob } from './modRouteGlob.enterprise'
import baseline from '../../../config/industry_baseline.json'

type IndustryManifest = { id: string; frontend: { menu: Array<{ path: string }> } }
const manifests = import.meta.glob<IndustryManifest>('../../../mods/industry/*-industry/manifest.json', { import: 'default' })
const packages = baseline.industry_packages as Record<string, { mod_id: string }>

describe('enterprise industry entry points', () => {
  it('loads the advertised physical business route and Vue component for every specialist package', async () => {
    const ids = baseline.onboarding_open_industry_ids.filter(id => id !== '通用').map(id => packages[id]!.mod_id)
    expect(new Set(ids).size).toBe(62)
    for (const id of ids) {
      const root = '../../../mods/industry/' + id
      const manifest = await manifests[root + '/manifest.json']!()
      const bundle = await modRouteGlob[root + '/frontend/routes.js']!()
      const entries = (bundle.modRoutes as Array<{path: string; component: () => Promise<{default: unknown}>}>)
        .filter(route => route.path.startsWith('/mod/' + id + '/'))
      const advertised = manifest.frontend.menu.filter(item => item.path.startsWith('/mod/' + id + '/'))
      expect(advertised.length, id).toBeGreaterThan(0)
      for (const item of advertised) {
        const route = entries.find(entry => entry.path === item.path)
        expect(route, item.path).toBeDefined()
        expect((await route!.component()).default, item.path).toBeTruthy()
      }
    }
  }, 120_000)
})
