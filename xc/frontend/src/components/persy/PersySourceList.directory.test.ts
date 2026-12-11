import { afterEach, expect, it } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import PersySourceList from './PersySourceList.vue'
let wrapper: VueWrapper | undefined
afterEach(() => wrapper?.unmount())
it.each([50, 100])('renders a %s-row page from 5000 sources and sends original query/tag/page actions', async size => {
  const docs = Array.from({ length: size }, (_, i) => ({ document_id: `doc-${i}`, source: `source-${i}`, metadata: { tags: ['本页标签'] } }))
  wrapper = mount(PersySourceList, { props: { documents: docs, deletingDocumentId: '', directory: { success: true, dataset_id: 'docs', documents: docs, total: 5000, offset: 0, limit: size, has_more: true }, query: '', tag: '' } })
  expect(wrapper.findAll('.source-row')).toHaveLength(size)
  expect(wrapper.get('.source-total').text()).toBe(`${size} / 5000 个来源`)
  expect(wrapper.find('.tag-filter').exists()).toBe(false) // Page tags never pretend to be a full-dataset facet.
  await wrapper.get('input[type="search"]').setValue('合同')
  await wrapper.get('input[type="text"]').setValue('末页')
  await wrapper.get('form').trigger('submit')
  expect(wrapper.emitted('filter')).toEqual([['合同', '末页']])
  const next = wrapper.findAll('nav button').find(button => button.text() === '下一页')!
  await next.trigger('click')
  expect(wrapper.emitted('page')).toEqual([[size, size]])
  await wrapper.get('.source-row__select').trigger('click')
  expect(wrapper.emitted('select')).toEqual([[docs[0]]])
  await wrapper.get('.source-row__delete').trigger('click')
  expect(wrapper.emitted('delete')).toEqual([[docs[0]]])
})
it('clears rendered rows while reloading or denied and offers a genuine retry', async () => {
  wrapper = mount(PersySourceList, { props: { documents: [{ document_id: 'old', source: 'private' }], deletingDocumentId: '', directory: { success: true, dataset_id: 'docs', documents: [], total: 0, offset: 0, limit: 50, has_more: false }, loading: true } })
  expect(wrapper.findAll('.source-row')).toHaveLength(0)
  await wrapper.setProps({ loading: false, error: '权限已撤销' })
  expect(wrapper.findAll('.source-row')).toHaveLength(0)
  await wrapper.get('[role="alert"] button').trigger('click')
  expect(wrapper.emitted('retry')).toHaveLength(1)
})
